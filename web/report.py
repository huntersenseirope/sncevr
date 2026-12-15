# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""
web/report.py
=============
What the `/api/backtest` response says beyond the strategy's numbers:

* `assumptions`: the assumptions the result was computed with (data
  source and period, execution rule, costs, sizing, stops, annualization,
  capital) and the SHA-256 fingerprint of the data used, to recognize two runs made on the same data;
* `benchmark_metrics`: return, CAGR, volatility, Sharpe and max
  drawdown of the Buy & Hold of the same period, computed with the same
  functions as the strategy's metrics;
* `bars`: OHLC candles and the two moving averages from the first
  evaluated bar, for the dashboard's price chart;
* `trade_levels`: stop and target of every trade on those bars; only with exit
  levels on;
* `costs_breakdown`: gross, commissions, slippage and net,
  in currency and in % of the capital, only on request (`costs_breakdown=true`: up to
  two extra backtests); without the parameter it is None (`null` in the JSON);
* `monthly_returns`: return of each month, of the strategy
  and of Buy & Hold;
* `relative_metrics`: beta, Jensen's alpha,
  correlation, tracking error and information ratio against the Buy & Hold of the
  same period and capital, on per-bar returns after the warm-up;
* `risk_profile`: for strategy and Buy & Hold,
  time under the maximum of the worst and average drawdown, recovery factor and class
  (cautious / moderate / aggressive; recovery) with the thresholds in the response;
* `monthly_summary`: whole and partial months,
  monthly averages and compound return, for the months bar chart.

`backtest_response` chooses the engine (`engine`): `vectorized` (default,
`BaseStrategy.backtest`) or `events` (`backtest/event_driven.py`: real orders of the
`PaperBroker`, also with a fixed quantity with `trade_quantity` > 0).

Sizing (`check_sizing`, `SIZER_CHOICES`). Parameters of GET
/api/backtest, of the `kind=backtest` jobs and of `static_api.backtest`: `sizer` (auto, percent, fixed,
volatility; default auto), `risk_pct`, `atr_mult`, `atr_window` (defaults 1, 2, 14; in the API, without
parameters, the bot's SIZER_*). `auto` = fixed quantity with `trade_quantity` > 0, otherwise share of the cash;
`volatility` = fixed risk per trade (`core.pipeline.VolatilitySizer`), only with the event-driven engine:
`engine=auto` becomes `events`, `engine=vectorized` is a 422 (SIZER_VECTORIZED_TEXT). `assumptions["sizing"]`
always has `sizer` (the one actually used: percent, fixed or volatility); with volatility also `risk_pct`,
`atr_mult`, `atr_window` and `rule` (VOLATILITY_RULE), and `position_size_pct` is the cap on the share.

Lens (`check_lens_request`, `LENS_CHOICES`, `LensSpec`). `lens` parameter of GET
/api/backtest, of the `kind=backtest` jobs and of `static_api.backtest`: off, 1m, 5m, 15m, 30m or 1h, finer candles
that decide only the ambiguous bars (stop and target in the same candle). Absent or `off`: no new key.
Unknown choice or lens not finer than the candles: 422 (same text in both). Otherwise `assumptions["lens"]`
says whether the lens was used and, if not, why (`LENS_*_REASON`: prudent rule, stop).

Pure module (only numpy and pandas): used by both main.py and web/static_api.py
in the browser (Pyodide), so the API and the serverless site give the same response.
It works on the backtest result and the data, not on the already rounded JSON.
"""

from __future__ import annotations

import copy
import hashlib
import math
import numbers
import re
from dataclasses import replace

import numpy as np
import pandas as pd

from core.pipeline import (
    VOLATILITY_DEFAULTS,
    VOLATILITY_MAX_ATR_MULT,
    VOLATILITY_MAX_RISK_PCT,
    check_volatility_number,
    check_volatility_window,
)
from strategy.metrics import (
    RELATIVE_MIN_TRACKING_ERROR_PCT,
    _bar_position,
    drawdown_episodes,
    infer_market,
    relative_stats,
    time_formatter,
    trade_confidence,
)
from strategy.quant_model import (
    EXIT_REASONS,
    BacktestResult,
    BaseStrategy,
    channel_floor,
    compute_metrics,
    exit_bars,
    exit_levels,
)

OHLCV = ("open", "high", "low", "close", "volume")
ENGINE = "vectorized"
ENGINES = ("vectorized", "events")
ENGINE_CHOICES = ("auto", *ENGINES)    # auto: events with a fixed quantity > 0, otherwise vectorized
LISTED_ORDERS = 50                     # rejected and skipped orders listed in the response (the others counted)
# Requested sizing (`sizer`) and 422 texts (the same for the API and the serverless site).
SIZER_CHOICES = ("auto", "percent", "fixed", "volatility")
SIZER_CHOICE_TEXT = "sizer must be one of {choices}, received {received!r}"
SIZER_FIXED_TEXT = "sizer=fixed requires trade_quantity > 0"
SIZER_QUANTITY_TEXT = "trade_quantity > 0 only applies with sizer=auto or fixed, received sizer={sizer}"
SIZER_VECTORIZED_TEXT = ("sizer=volatility requires engine=events: the vectorized backtest does not model volatility-based "
                         "quantity")
# Day limits and loss budget (only with the event-driven engine).
DAILY_NUMBER_TEXT = "{name} must be a finite number between 0 (off) and 100 (excluded), received {received!r}"
DAILY_VECTORIZED_TEXT = ("daily_loss_pct and daily_profit_pct require engine=events: the vectorized backtest does not "
                         "model the daily limits or the daily loss budget")
VOLATILITY_RULE = ("quantity = cash × risk_pct / 100 / (atr_mult × Wilder ATR of the signal candle), at "
                   "most position_size_pct% of cash, rounded down to 6 decimals")
EXECUTION_RULES = {
    "next_open": "Signal computed at the bar's close; order executed at the next bar's open "
                 "(no look-ahead), with commission and slippage on every position change.",
    "close": "Order executed at the signal bar's close: not possible in reality, only useful for comparison.",
}
BENCHMARK_KEYS = ("total_return_pct", "cagr_pct", "annual_volatility_pct", "sharpe_ratio", "max_drawdown_pct")
_FINGERPRINT_VERSION = b"qts-ohlcv-v1\n"


def dataset_sha256(data: pd.DataFrame) -> str:
    """
    SHA-256 fingerprint of the OHLCV data, the same with pandas 2 and 3 (also in Pyodide).

    Canonical form: a header with the columns present among open, high,
    low, close and volume (in this order, the others are ignored), then the index
    as 64-bit integers in nanoseconds (`as_unit("ns").asi8`: the index's unit,
    us with pandas 3 and ns with pandas 2, does not matter) and the values as
    little-endian float64, column after column. NaN and -0.0 are written in a
    single way. No `hash_pandas_object`, which depends on the version.

    Time zone: with a time-zone index the fingerprint is that of the UTC instants
    (the same instant in two zones gives the same fingerprint); an index without a time zone
    is treated as if it were already in UTC (its hours are taken as they are).
    """
    cols = [c for c in OHLCV if c in data.columns]
    index = data.index
    if isinstance(index, pd.DatetimeIndex):
        stamps = index.as_unit("ns").asi8.astype("<i8")
        kind = b"ns"
    else:                                    # non-time index (series built by hand in the tests)
        stamps = np.asarray(index, dtype="<f8")
        kind = b"f8"
    h = hashlib.sha256(_FINGERPRINT_VERSION)
    h.update(kind + b"|" + ",".join(cols).encode() + b"|" + str(len(data)).encode() + b"\n")
    h.update(np.ascontiguousarray(stamps).tobytes())
    for col in cols:
        values = data[col].to_numpy(dtype="float64", na_value=np.nan) + 0.0       # + 0.0: -0.0 becomes 0.0
        values = np.where(np.isnan(values), np.nan, values).astype("<f8")        # a single NaN
        h.update(np.ascontiguousarray(values).tobytes())
    return h.hexdigest()


def candle_quality(data: pd.DataFrame, interval: str | None, symbol: str | None) -> dict | None:
    """
    Candle quality of the backtest's data (`utils.candle_checks.validate_ohlcv`) with the
    symbol's market (`infer_market`): prices ≤ 0 or non-numeric and high < low are errors, gaps and zero
    volume are warnings. None without an interval, with an interval the check does not know, or without the module
    (a serverless site built without `utils/candle_checks.py`, which is in OPTIONAL_PY_FILES).
    """
    try:
        from utils.candle_checks import validate_ohlcv   # here: the module may be missing on the serverless site
    except ImportError:
        return None
    if not interval:
        return None
    try:
        # With the symbol: gaps according to the exchange calendar.
        return validate_ohlcv(data, str(interval), infer_market(str(symbol or "")), symbol=symbol)
    except ValueError:
        return None


# With BOT_MODE=approval the bot waits for a tap on Telegram for the strategy's BUYs and sales; the backtest does not.
APPROVALS_ASSUMPTION = "the backtest assumes all approvals are given (BOT_MODE=approval is not simulated)"


def backtest_assumptions(result, tail: dict, bars_per_year: int | None, data: pd.DataFrame,
                         engine: str = ENGINE, lens: dict | None = None, rating: dict | None = None) -> dict:
    """
    The backtest's assumptions, from the computation's response (`result`), from the response's
    common fields (`tail`: at least `data_source`), from the requested annualization
    factor (`bars_per_year`; None = measured from the dates) and
    from the data passed to the backtest (`data`, warm-up included). `engine` is the
    engine that produced `result`: with `events` the sizing also reports the fixed
    quantity (`trade_quantity`, 0 = share of the cash), which that engine models.

    `sizing` always reports `sizer`, the sizing used: `percent` with the vectorized one;
    with the event-driven engine the metrics' one (`percent`, `fixed` or `volatility`), and with `volatility` also
    `risk_pct`, `atr_mult`, `atr_window` and the rule (`VOLATILITY_RULE`); `position_size_pct` is the cap.

    `data_warning` is true when the data is the simulated series (`mock`),
    requested or used as a fallback because Yahoo does not answer. `candle_quality` is the check
    of the candles of `data` (`candle_quality`; None if it cannot be done).

    `lens`: the `LensSpec` of the requested lens; only then is there `lens` = `{"requested", "used",
    "reason", "interval", "period", "data_source", "rows", "start", "end", "sha256"}` (`sha256` =
    `dataset_sha256` of the lens candles). With `used=false` the reason is in `reason`, `period` is the
    computed one, `data_source`, `start`, `end` and `sha256` are null and `rows` 0.

    `rating`: the `RatingSpec` of the requested consensus filter; only then is there `rating_filter` = `{"mode",
    "used", "reason", "daily", "data_source", "rule"}`. With `used=false` the filter was off and `reason` says why.
    """
    m = result.metrics
    p = m.get("params", {})
    execution = p.get("execution", "next_open")
    source = tail.get("data_source")
    return {
        "data_source": source,
        "data_warning": source == "mock",
        "period_start": m.get("start"),
        "period_end": m.get("end"),
        "data_start": m.get("data_start"),
        "warmup_bars": m.get("warmup_bars"),
        "bars": m.get("bars"),
        "execution": {"mode": execution, "rule": EXECUTION_RULES.get(execution, execution)},
        "fee_bps": p.get("fee_bps"),
        "slippage_bps": p.get("slippage_bps"),
        "sizing": _sizing_assumption(m, p, engine),
        "stops": {k: p.get(k) for k in ("stop_loss_pct", "take_profit_pct", "trailing_pct",
                                         *(("trailing_channel_bars",) if p.get("trailing_channel_bars") is not None
                                           else ()))},
        "annualization": {"bars_per_year": m.get("bars_per_year"), "method": "market" if bars_per_year else "measured"},
        "initial_capital": m.get("initial_capital"),
        "engine": engine,
        "dataset_sha256": dataset_sha256(data),
        "dataset_rows": int(len(data)),
        "candle_quality": candle_quality(data, tail.get("interval"), tail.get("symbol")),
        "approvals": APPROVALS_ASSUMPTION,
        **({"lens": _lens_assumption(lens)} if lens else {}),
        **({"rating_filter": _rating_assumption(rating)} if rating else {}),
    }


def _sizing_assumption(m: dict, p: dict, engine: str) -> dict:
    """`assumptions["sizing"]` from the result's metrics: see `backtest_assumptions`."""
    if engine != "events":
        return {"sizer": "percent", "position_size_pct": p.get("position_size_pct", 100.0),
                "trade_quantity_modeled": False}
    sizer = m.get("sizing", "percent")
    out = {"sizer": sizer, "position_size_pct": m.get("position_size_pct"), "trade_quantity": m.get("trade_quantity", 0.0),
           "trade_quantity_modeled": True}
    if sizer == "volatility":
        out.update(m.get("volatility_sizing") or {})
        out["rule"] = VOLATILITY_RULE
    return out


def benchmark_metrics(result) -> dict:
    """
    Metrics of the Buy & Hold of the same period, capital and costs (`benchmark_curve`
    of the result), computed by `compute_metrics` like the strategy's and with
    the same annualization factor (`metrics["bars_per_year"]`).
    """
    m = result.metrics
    capital = float(m["initial_capital"])
    curve = _benchmark_curve(result).astype(float)      # a hand-built result has no benchmark
    # Per-bar returns from the curve; the first bar starts from the initial capital.
    prev = curve.shift(1)
    prev.iloc[0] = capital
    returns = curve / prev - 1
    params = m.get("params", {})
    out = compute_metrics(
        strategy_returns=returns,
        asset_returns=returns,
        equity=curve,
        trades=result.trades.iloc[0:0],
        initial_capital=capital,
        risk_free_rate=params.get("risk_free_rate", 0.0),
        bars_per_year=m["bars_per_year"],
    )
    return {k: out[k] for k in BENCHMARK_KEYS}


def _benchmark_curve(result) -> pd.Series:
    """Buy & Hold curve of the result; a hand-built one, without it, derives it from the closes (like `to_dict`)."""
    curve = result.benchmark_curve
    if curve is None:
        close = result.signals["close"].iloc[-len(result.equity_curve):]
        curve = float(result.metrics["initial_capital"]) * close / close.iloc[0]
    return curve


def monthly_returns(equity: pd.Series, capital: float, benchmark: pd.Series | None = None) -> list[dict]:
    """
    Return of each month in %: equity at the month's last bar against the one
    at the previous month's last bar (the first month against `capital`). So the product of
    (1 + m) is the total return, final equity / capital − 1. `benchmark` (Buy & Hold,
    aligned to the curve from the end) gives `benchmark_pct` the same way; without it, None.

    Rows `{"month": "YYYY-MM", "return_pct", "benchmark_pct"}` only for the months with bars, in the order
    of the curve; the month is that of the index date as it is (UTC for intraday data). A
    non-temporal or empty index has no months ([]). A month that starts from a zero (or
    non-finite) equity has None. Unrounded numbers, so the product comes out right.
    """
    if not isinstance(equity.index, pd.DatetimeIndex) or not len(equity):
        return []
    idx = equity.index
    key = np.asarray(idx.year * 100 + idx.month)
    ends = np.flatnonzero(np.r_[key[1:] != key[:-1], True])       # last bar of each month

    def by_month(curve) -> list:
        values = np.asarray(curve, dtype=float)[ends]
        prev = np.r_[float(capital), values[:-1]]
        out = []
        for a, b in zip(prev, values):
            ok = math.isfinite(a) and a > 0 and math.isfinite(b)
            out.append(float((b / a - 1) * 100) + 0.0 if ok else None)
        return out

    strat = by_month(equity.to_numpy(dtype=float))
    if benchmark is None:
        bench = [None] * len(ends)
    else:                                   # aligned from the end; if it is shorter, the first bars do not have it
        b = np.asarray(benchmark, dtype=float)[-len(equity):]
        bench = by_month(np.r_[np.full(len(equity) - len(b), np.nan), b])
    return [{"month": f"{key[e] // 100:04d}-{key[e] % 100:02d}", "return_pct": r, "benchmark_pct": b}
            for e, r, b in zip(ends, strat, bench)]


# ============================================================ Relative metrics, risk profile, months
# Computed on the already finished result (after the fact), without touching `compute_metrics` or the earlier keys:
# `report()` adds `relative_metrics`, `risk_profile` and `monthly_summary`.

def _rounded(value, digits: int):
    """Number rounded for the JSON (`+ 0.0`: no -0.0), None if missing or not finite."""
    if value is None or not math.isfinite(value):
        return None
    return round(float(value), digits) + 0.0


# ------------------------------------------------------------ Relative metrics
RELATIVE_MIN_BARS = 30                     # below: few_bars = true and a note (it is computed anyway)
# RELATIVE_MIN_TRACKING_ERROR_PCT (0.01% annual: IR not defined below) comes from strategy.metrics, which uses it.
RELATIVE_METHOD = ("Per-bar returns of the strategy and of Buy & Hold over the same period and capital, from the first "
                   "bar in which Buy & Hold is invested (after warm-up); beta = cov/var; annual Jensen alpha "
                   "= (mean strategy excess − beta × mean B&H excess) × bars per year; tracking error = "
                   "standard deviation of active returns × √bars per year; information ratio = mean/standard deviation of "
                   "active returns × √bars per year. Same bars per year and risk-free rate as Sharpe.")
REL_SHORT_TEXT = "Fewer than 2 bars with Buy & Hold invested: relative metrics cannot be computed"
REL_FEW_TEXT = "Fewer than {n} bars: unreliable estimates"
REL_FLAT_BENCH_TEXT = "Buy & Hold unchanged over the period: beta, alpha and correlation are undefined"
REL_FLAT_STRATEGY_TEXT = "Strategy unchanged over the period (always in cash): correlation is undefined"
REL_SAME_TEXT = ("Strategy and Buy & Hold with the same returns (tracking error below 0.01% a year): information "
                 "ratio is undefined")
REL_DROPPED_TEXT = "{n} bars without a valid return excluded (equity zero or not finite)"


def relative_metrics(result) -> dict:
    """
    `relative_metrics` key: beta, annual Jensen's alpha, correlation, tracking error,
    information ratio and annual active return of the strategy against the Buy & Hold of the same curve
    (`_benchmark_curve`, from bar t0 after the warm-up), with `strategy.metrics.relative_stats` and the same
    bars a year (`metrics["bars_per_year"]`) and Sharpe's risk-free rate. Beta and correlation to 4 decimals,
    percentages to 2, IR to 3; `notes` in the order SHORT (and nothing else) or FEW, DROPPED, FLAT_BENCH, FLAT_STRATEGY, SAME.
    """
    m = result.metrics
    stats = relative_stats(result.equity_curve, _benchmark_curve(result), m["bars_per_year"],
                           m.get("params", {}).get("risk_free_rate", 0.0))
    bars = stats["bars"]
    te = stats["tracking_error_annual"]
    if bars < 2:
        notes = [REL_SHORT_TEXT]
    else:
        notes = []
        if bars < RELATIVE_MIN_BARS:
            notes.append(REL_FEW_TEXT.format(n=RELATIVE_MIN_BARS))
        if stats["dropped_bars"]:
            notes.append(REL_DROPPED_TEXT.format(n=stats["dropped_bars"]))
        if stats["flat_benchmark"]:
            notes.append(REL_FLAT_BENCH_TEXT)
        if stats["flat_strategy"]:
            notes.append(REL_FLAT_STRATEGY_TEXT)
        if te is not None and te * 100 < RELATIVE_MIN_TRACKING_ERROR_PCT:
            notes.append(REL_SAME_TEXT)

    def pct(key, digits=2):
        return _rounded(stats[key] * 100, digits) if stats[key] is not None else None

    return {
        "method": RELATIVE_METHOD,
        "bars": bars, "dropped_bars": stats["dropped_bars"], "few_bars": bars < RELATIVE_MIN_BARS,
        "beta": _rounded(stats["beta"], 4), "alpha_annual_pct": pct("alpha_annual"),
        "correlation": _rounded(stats["correlation"], 4),
        "tracking_error_pct": pct("tracking_error_annual"), "information_ratio": _rounded(stats["information_ratio"], 3),
        "active_return_annual_pct": pct("active_return_annual"),
        "notes": notes,
    }


# ------------------------------------------------------------ Risk profile
RISK_THRESHOLDS = {"prudent_max_drawdown_pct": 10.0, "prudent_max_volatility_pct": 15.0,
                   "aggressive_max_drawdown_pct": 25.0, "fast_recovery_bars": 20, "slow_recovery_bars": 100,
                   "min_bars": 30}
RISK_LEVELS = ("cautious", "moderate", "aggressive")
RECOVERY_CLASSES = ("fast", "medium", "slow", "not recovered", "no drawdown")
RISK_RULES_TEXT = ("Our own thresholds, to be tuned: cautious if max drawdown < {prudent_max_drawdown_pct:g}% and annual "
                   "volatility < {prudent_max_volatility_pct:g}%; aggressive if max drawdown > "
                   "{aggressive_max_drawdown_pct:g}%; otherwise moderate. Recovery of the worst drawdown: fast "
                   "under {fast_recovery_bars} bars, slow over {slow_recovery_bars} (backtest bars: with "
                   "intraday candles that is only a few hours). Under {min_bars} bars no class.").format(**RISK_THRESHOLDS)
LEVEL_TEXTS = {
    "cautious": ("cautious (max drawdown below {prudent_max_drawdown_pct:g}% and annual volatility below "
                 "{prudent_max_volatility_pct:g}%)").format(**RISK_THRESHOLDS),
    "moderate": "moderate (neither cautious nor aggressive)",
    "aggressive": "aggressive (max drawdown above {aggressive_max_drawdown_pct:g}%)".format(**RISK_THRESHOLDS),
}
RECOVERY_TEXTS = {
    "fast": "fast (fewer than {fast_recovery_bars:g} bars to get back to the high)".format(**RISK_THRESHOLDS),
    "medium": "medium ({fast_recovery_bars:g} to {slow_recovery_bars:g} bars)".format(**RISK_THRESHOLDS),
    "slow": "slow (more than {slow_recovery_bars:g} bars)".format(**RISK_THRESHOLDS),
    "not recovered": "not recovered: at the end of the period equity is still below the high before the worst drawdown",
    "no drawdown": "no drawdown: equity never fell below a previous high",
}
RISK_UNCLASSIFIED_TEXT = "unclassified: fewer than {min_bars} bars".format(**RISK_THRESHOLDS)


def classify_risk(max_dd_pct, vol_pct, tuw_bars, recovered: bool, has_drawdown: bool, bars: int,
                  thresholds: dict = RISK_THRESHOLDS) -> tuple:
    """
    Risk and recovery class `(level, recovery)` with the thresholds `thresholds` (`RISK_THRESHOLDS`), on the values
    shown (max drawdown and annual volatility in %, rounded as in the response):

    - fewer than `min_bars` bars: `(None, None)`;
    - `level`: «cautious» if |max DD| < cautious **and** volatility < cautious; «aggressive» if |max DD| > aggressive;
      otherwise «moderate» (on the edge: exactly 25 moderate, exactly 10 not cautious). A missing value: None;
    - `recovery` of the worst drawdown: «no drawdown», «not recovered», «fast» below `fast_recovery_bars`,
      «slow» beyond `slow_recovery_bars`, otherwise «medium» (both edges included).
    """
    if bars < thresholds["min_bars"]:
        return None, None
    if max_dd_pct is None or vol_pct is None:
        level = None
    elif abs(max_dd_pct) < thresholds["prudent_max_drawdown_pct"] and vol_pct < thresholds["prudent_max_volatility_pct"]:
        level = "cautious"
    elif abs(max_dd_pct) > thresholds["aggressive_max_drawdown_pct"]:
        level = "aggressive"
    else:
        level = "moderate"
    if not has_drawdown:
        recovery = "no drawdown"
    elif not recovered or tuw_bars is None:
        recovery = "not recovered"
    elif tuw_bars < thresholds["fast_recovery_bars"]:
        recovery = "fast"
    elif tuw_bars > thresholds["slow_recovery_bars"]:
        recovery = "slow"
    else:
        recovery = "medium"
    return level, recovery


def _bars_text(n: int) -> str:
    return f"{n} bar" if n == 1 else f"{n} bars"


def _risk_profile(curve: pd.Series, capital: float, shown: dict) -> dict:
    """Profile of a curve (strategy or Buy & Hold); `shown` = max drawdown, volatility and return shown."""
    values = np.asarray(curve, dtype=float)
    n = len(values)
    episodes = drawdown_episodes(values)
    index = curve.index
    fmt = time_formatter(index) if isinstance(index, pd.DatetimeIndex) else None

    def date(pos):
        return fmt(index[pos]) if fmt is not None and pos is not None else None

    worst = None
    if episodes:
        with np.errstate(divide="ignore", invalid="ignore"):
            dd = values / np.fmax.accumulate(values) - 1
        low = int(np.nanargmin(dd))
        worst = next(e for e in episodes if e["start"] <= low <= e["end"])
    recovered_eps = [e for e in episodes if e["recovery"] is not None]
    if worst is None:
        tuw = days = None
        tuw_text = "no drawdown"
        worst_out = None
        recovery_factor = None
    else:
        recovered = worst["recovery"] is not None
        under = worst["end"] - worst["start"] + 1
        tuw = worst["recovery"] - worst["peak"] if recovered else None
        days = None
        if recovered and isinstance(index, pd.DatetimeIndex):
            days = _rounded((index[worst["recovery"]] - index[worst["peak"]]).total_seconds() / 86_400, 2)
        tuw_text = _bars_text(tuw) if recovered else f"not recovered (below the high for {_bars_text(under)})"
        worst_out = {"depth_pct": _rounded(worst["depth"] * 100, 2), "peak": date(worst["peak"]),
                     "trough": date(worst["trough"]), "recovery": date(worst["recovery"]), "recovered": recovered,
                     "bars_under_water": int(under)}
        recovery_factor = _rounded((values[-1] / capital - 1) / abs(worst["depth"]), 3)
    level, recovery = classify_risk(shown.get("max_drawdown_pct"), shown.get("annual_volatility_pct"), tuw,
                                    worst is not None and worst["recovery"] is not None, worst is not None, n)
    unclassified = n < RISK_THRESHOLDS["min_bars"]
    return {
        "bars": n,
        "max_drawdown_pct": shown.get("max_drawdown_pct"),
        "annual_volatility_pct": shown.get("annual_volatility_pct"),
        "total_return_pct": shown.get("total_return_pct"),
        "recovery_factor": recovery_factor,
        "time_under_water_bars": tuw, "time_under_water_days": days, "time_under_water_text": tuw_text,
        "worst_drawdown": worst_out,
        "avg_time_under_water_bars": (_rounded(sum(e["recovery"] - e["peak"] for e in recovered_eps) / len(recovered_eps), 2)
                                      if recovered_eps else None),
        "drawdowns": len(episodes), "recovered_drawdowns": len(recovered_eps),
        "level": level,
        "level_text": RISK_UNCLASSIFIED_TEXT if unclassified else LEVEL_TEXTS.get(level),
        "recovery": recovery,
        "recovery_text": RISK_UNCLASSIFIED_TEXT if unclassified else RECOVERY_TEXTS.get(recovery),
    }


def risk_profile(result, benchmark_metrics: dict) -> dict:
    """
    `risk_profile` key: for the strategy (`equity_curve`, `result.metrics`) and for the
    Buy & Hold of the same capital and period (`_benchmark_curve`, `benchmark_metrics` already computed by `report`)
    time under the maximum of the worst and average drawdown of the recovered episodes (`drawdown_episodes`), recovery
    factor (net return / |max drawdown|, from the curve) and class with the declared thresholds (`RISK_THRESHOLDS`,
    `RISK_RULES_TEXT`), computed on the values shown (`classify_risk`).
    """
    m = result.metrics
    capital = float(m.get("params", {}).get("initial_capital", m["initial_capital"]))
    return {
        "thresholds": dict(RISK_THRESHOLDS),
        "rules": RISK_RULES_TEXT,
        "strategy": _risk_profile(result.equity_curve, capital, m),
        "benchmark": _risk_profile(_benchmark_curve(result), capital, benchmark_metrics),
    }


# ------------------------------------------------------------ Backtest: summary of the months
MONTHLY_RULE_TEXT = ("Return of each month: equity at the month's last bar against the last of the previous month (the first "
                     "month against the capital). The first and the last month are partial and stay out of the average of "
                     "whole months; arithmetic mean of the months.")
MONTHLY_FEW_TEXT = "Fewer than 3 months: the first and the last are partial, no average over whole months"
MONTHLY_NO_MONTHS_TEXT = "No months: the data index is not made of dates"


def _mean(values: list):
    present = [v for v in values if v is not None]
    if not present:
        return None
    total = 0.0
    for v in present:                       # from left to right, like the page
        total += v
    return total / len(present) + 0.0


def _compounded(values: list):
    if not values or any(v is None for v in values):
        return None
    product = 1.0
    for v in values:
        product *= 1 + v / 100
    return (product - 1) * 100 + 0.0


def monthly_summary(rows: list[dict]) -> dict:
    """
    `monthly_summary` key from the rows of `monthly_returns` (the same numbers as the
    table): the first and last months are always partial; arithmetic averages of the whole months (the chart's line)
    and of all of them, positive whole months, compound return (∏(1 + r) − 1 = the curve's total return), for the
    strategy and Buy & Hold. Unrounded numbers; months without a value (None) stay out of the averages and
    make the compound None.
    """
    months = len(rows)
    partial = [rows[0]["month"], rows[-1]["month"]] if months >= 2 else [r["month"] for r in rows]
    full = rows[1:-1]
    strat_full = [r["return_pct"] for r in full]
    bench_full = [r["benchmark_pct"] for r in full]
    note = MONTHLY_NO_MONTHS_TEXT if months == 0 else MONTHLY_FEW_TEXT if not full else None
    return {
        "rule": MONTHLY_RULE_TEXT,
        "months": months, "full_months": len(full), "partial_months": partial,
        "mean_full_pct": _mean(strat_full), "benchmark_mean_full_pct": _mean(bench_full),
        "mean_all_pct": _mean([r["return_pct"] for r in rows]),
        "benchmark_mean_all_pct": _mean([r["benchmark_pct"] for r in rows]),
        "positive_full_months": sum(1 for v in strat_full if v is not None and v > 0),
        "benchmark_positive_full_months": sum(1 for v in bench_full if v is not None and v > 0),
        "compounded_pct": _compounded([r["return_pct"] for r in rows]),
        "benchmark_compounded_pct": _compounded([r["benchmark_pct"] for r in rows]),
        "note": note,
    }


def _num(value, digits: int = 8):
    """Number for the chart's JSON: `digits` significant digits (also fine for tiny prices), None if missing."""
    v = float(value)
    return float(f"{v:.{digits}g}") + 0.0 if math.isfinite(v) else None


def price_bars(result, data: pd.DataFrame, strategy: BaseStrategy | None = None) -> list[dict]:
    """
    Candles and moving averages of the evaluated bars (the same dates as `equity_curve`), for the
    price chart: `date` (same format as the curve), `open`, `high`, `low`, `close`,
    `sma_short`, `sma_long` (8 significant digits; None if missing).

    The averages come from the vectorized backtest's signals (`result.signals`); the event-driven
    backtest does not have them and `strategy.generate_signals(data)` computes them on the same data. A
    strategy without moving averages (RSI/MACD) gives `sma_short` and `sma_long` None.
    """
    n = len(result.equity_curve)
    signals = getattr(result, "signals", None)
    if signals is None:
        if strategy is None:
            raise ValueError("Without the backtest signals the moving-average strategy is required.")
        signals = strategy.generate_signals(data)
    rows = data.iloc[len(data) - n:]
    sig = signals.iloc[len(signals) - n:]
    fmt = time_formatter(data.index)
    cols = {c: (rows[c].to_numpy(dtype=float) if c in rows.columns else np.full(n, np.nan))
            for c in ("open", "high", "low", "close")}
    cols.update({c: (sig[c].to_numpy(dtype=float) if c in sig.columns else np.full(n, np.nan))
                 for c in ("sma_short", "sma_long")})
    keys = ("open", "high", "low", "close", "sma_short", "sma_long")
    return [{"date": fmt(ts), **{k: _num(cols[k][i]) for k in keys}} for i, ts in enumerate(rows.index)]


def trade_levels(result, data: pd.DataFrame, strategy: BaseStrategy) -> list[dict] | None:
    """
    Stop and target of every trade, for the price chart: one item per `round_trips` row, same order,
    or None without exit levels. `first` and `last` are positions in `bars` (inclusive): the bars the engines
    checked. `stop` is the active one (the highest of fixed, trailing and channel) as `[[position, level], …]`,
    a new item only when the level changes ([] without a stop); `target` is a number or None.
    Same rule as `_protective_exits` / `_bar_exit`; on a gap the level stays where it was.
    """
    params, levels = strategy.params, exit_levels(strategy.params)
    if not levels or result.round_trips is None:
        return None
    index = result.equity_curve.index
    n, t0, on_close = len(index), len(data) - len(index), params.execution == "close"
    c, h, low = (data[k].to_numpy(dtype=float) for k in ("close", "high", "low"))
    o = data["open"].to_numpy(dtype=float) if "open" in data.columns else None
    _, hi, _ = exit_bars(c[t0:], None if o is None else o[t0:], h[t0:], low[t0:])   # same slice as the engines
    sl, tp, tr = (None if levels.get(k) is None else levels[k] / 100
                  for k in ("stop_loss_pct", "take_profit_pct", "trailing_pct"))
    floor = None
    if "trailing_channel_bars" in levels:                                           # whole series, as in the engines
        floor = channel_floor(exit_bars(c, o, h, low)[2], levels["trailing_channel_bars"])[t0:]
    out = []
    for r in result.round_trips.to_dict("records"):
        first = _bar_position(index, r["entry_time"]) + int(on_close)
        if r["status"] == "open":
            last = n - 1
        else:
            last = _bar_position(index, r["exit_time"])
            if not on_close and r["exit_reason"] not in EXIT_REASONS[1:]:
                last -= 1                                   # sold at the open: that bar is not checked
        p_in = float(r["entry_price"])
        stop = np.full(max(last - first + 1, 0), np.nan)
        if len(stop):
            if sl is not None:
                stop = np.fmax(stop, p_in * (1 - sl))
            if tr is not None:
                peak = np.maximum.accumulate(np.concatenate(([p_in], hi[first:last])))
                stop = np.fmax(stop, peak * (1 - tr))
            if floor is not None:
                stop = np.fmax(stop, np.fmax.accumulate(floor[first:last + 1]))
        steps = [[first + i, _num(v)] for i, v in enumerate(stop)
                 if np.isfinite(v) and (i == 0 or v != stop[i - 1])]
        out.append({"first": first, "last": last, "stop": steps,
                    "target": None if tp is None else _num(p_in * (1 + tp))})
    return out


def event_to_dict(ev, index: pd.Index | None = None) -> dict:
    """
    Result of the event-driven backtest (`EventBacktestResult`) in the format of
    `BacktestResult.to_dict`: same keys (`metrics`, `equity_curve`, `trades`,
    `round_trips`, `warmup`) and same roundings, plus `rejected` and `skipped`. The orders
    carry quantity, commission and reason but **not** `order_id`: they are random uuids,
    and two equal backtests (API and serverless site) must give the same JSON.
    `in_market` is the position held when the bar's equity is recorded. Of `rejected`
    and `skipped` only the first `LISTED_ORDERS` are listed (the dashboard uses the count), with the
    total in `rejected_total` and `skipped_total`. `index`
    (the data's index, warm-up included) chooses the date format like
    `to_dict`; without it, the curve's.
    """
    fmt = time_formatter(ev.equity_curve.index if index is None else index)
    bench = ev.benchmark_curve.to_numpy()
    held = ev.positions.to_numpy()
    closed = ev.round_trips.loc[ev.round_trips["status"] == "closed", "net_pct"].tolist()
    metrics = ev.metrics if "expectancy_ci95_pct" in ev.metrics else {**ev.metrics, **trade_confidence(closed)}

    def orders(frame: pd.DataFrame, fields: tuple[str, ...]) -> list[dict]:
        out = []
        for d, row in frame.iterrows():
            item = {"date": fmt(d)}
            for k in fields:
                v = row[k]
                item[k] = (round(float(v), {"price": 4, "quantity": 6, "fee": 4}[k]) if k in ("price", "quantity", "fee")
                           else (v if isinstance(v, str) else None))
            out.append(item)
        return out

    # Same serialization as the vectorized trade table (uses only `round_trips`).
    trips = BacktestResult._round_trips_json(ev, fmt)
    return {
        "metrics": metrics,
        "equity_curve": [{"date": fmt(d), "equity": round(float(v), 2), "benchmark": round(float(bench[i]), 2),
                          "in_market": int(held[i])} for i, (d, v) in enumerate(ev.equity_curve.items())],
        "trades": orders(ev.trades, ("side", "price", "quantity", "fee", "reason")),
        "round_trips": trips,
        "rejected": orders(ev.rejected.iloc[:LISTED_ORDERS], ("side", "price", "quantity", "reason")),
        "rejected_total": int(len(ev.rejected)),
        "skipped": orders(ev.skipped.iloc[:LISTED_ORDERS], ("side", "price", "quantity", "reason")),
        "skipped_total": int(len(ev.skipped)),
        # Indicator warm-up, like the vectorized `to_dict()["warmup"]` (a copy).
        **({"warmup": copy.deepcopy(ev.warmup)} if getattr(ev, "warmup", None) is not None else {}),
    }


def check_engine(engine: str, trade_quantity) -> tuple[str, float]:
    """
    Engine and fixed quantity of a backtest request, as the API and the serverless
    site accept them: `engine` among `ENGINE_CHOICES` (no text cleaning), `trade_quantity` a
    finite number >= 0 (0 = share of the cash). `auto` (the default) becomes `events` with a
    quantity > 0 and `vectorized` otherwise: so the `params` of /api/status, which carry the bot's
    quantity, are a valid request. A quantity > 0 with `engine="vectorized"` requested is a
    `ValueError`: the vectorized backtest does not model it. Returns the engine actually used.
    """
    if engine not in ENGINE_CHOICES:
        raise ValueError(f"engine must be one of {list(ENGINE_CHOICES)}, received {engine!r}")
    ok = isinstance(trade_quantity, numbers.Real) and not isinstance(trade_quantity, bool)
    if not ok or not math.isfinite(trade_quantity) or trade_quantity < 0:
        raise ValueError("trade_quantity must be a finite number greater than or equal to 0 (0 = share of cash)")
    if engine == "auto":
        engine = "events" if trade_quantity > 0 else "vectorized"
    if engine == "vectorized" and trade_quantity > 0:
        raise ValueError("trade_quantity > 0 requires engine=events: the vectorized backtest does not model "
                         "a fixed quantity")
    return engine, float(trade_quantity)


def check_daily_number(name: str, value) -> float:
    """Day limit in %: None or 0 = off, otherwise a finite number in (0, 100)."""
    if value is None:
        return 0.0
    ok = isinstance(value, numbers.Real) and not isinstance(value, bool)
    if not (ok and math.isfinite(value) and 0 <= value < 100):
        raise ValueError(DAILY_NUMBER_TEXT.format(name=name, received=value))
    return float(value)


def check_sizing(engine: str, trade_quantity, sizer: str = "auto", risk_pct=VOLATILITY_DEFAULTS["risk_pct"],
                 atr_mult=VOLATILITY_DEFAULTS["atr_mult"], atr_window=VOLATILITY_DEFAULTS["atr_window"],
                 daily_loss_pct=None, daily_profit_pct=None) -> tuple[str, dict]:
    """
    Engine and sizing of a backtest request, as the API and the serverless site accept them;
    `ValueError` (422) with the same text in both. Checks in this order:

    1. `engine` and `trade_quantity` as `check_engine` (same texts);
    2. `sizer` among `SIZER_CHOICES` (no text cleaning);
    3. `risk_pct`, then `atr_mult`: finite numbers, 0 < x <= 100 (always validated, even with another sizer);
    4. `atr_window`: integer between 1 and 500;
    5. `sizer=fixed` requires `trade_quantity` > 0;
    6. `trade_quantity` > 0 only with `sizer` auto or fixed;
    7. `sizer=volatility` requires the event-driven engine: `engine=auto` becomes `events`, `vectorized` is an error;
    8. `daily_loss_pct` and `daily_profit_pct` (None or 0 = off, otherwise 0 < x < 100; always
       validated): with one on they count like `sizer=volatility` at point 7 (`auto` becomes `events`, `vectorized`
       is an error with DAILY_VECTORIZED_TEXT).

    Returns (engine used, spec) with spec = {"sizer": percent|fixed|volatility (the one used),
    "trade_quantity": float, "volatility": {"risk_pct", "atr_mult", "atr_window"} or None,
    "daily": {"daily_loss_pct", "daily_profit_pct"}} (the `daily` key only with a limit on).
    """
    used, quantity = check_engine(engine, trade_quantity)
    if sizer not in SIZER_CHOICES:
        raise ValueError(SIZER_CHOICE_TEXT.format(choices=list(SIZER_CHOICES), received=sizer))
    risk = check_volatility_number("risk_pct", risk_pct, VOLATILITY_MAX_RISK_PCT)
    mult = check_volatility_number("atr_mult", atr_mult, VOLATILITY_MAX_ATR_MULT)
    window = check_volatility_window("atr_window", atr_window)
    if sizer == "fixed" and not quantity > 0:
        raise ValueError(SIZER_FIXED_TEXT)
    if sizer in ("percent", "volatility") and quantity > 0:
        raise ValueError(SIZER_QUANTITY_TEXT.format(sizer=sizer))
    volatility = None
    if sizer == "volatility":
        if engine == "vectorized":
            raise ValueError(SIZER_VECTORIZED_TEXT)
        used = "events"
        volatility = {"risk_pct": risk, "atr_mult": mult, "atr_window": window}
    loss = check_daily_number("daily_loss_pct", daily_loss_pct)
    profit = check_daily_number("daily_profit_pct", daily_profit_pct)
    daily = None
    if loss > 0 or profit > 0:
        if engine == "vectorized":
            raise ValueError(DAILY_VECTORIZED_TEXT)
        used = "events"
        daily = {"daily_loss_pct": loss, "daily_profit_pct": profit}
    effective = "volatility" if volatility else ("fixed" if quantity > 0 else "percent")
    spec = {"sizer": effective, "trade_quantity": quantity, "volatility": volatility}
    if daily is not None:
        spec["daily"] = daily                       # only with a limit on: without it, the spec is the earlier one
    return used, spec


# Lens of GET /api/backtest, of the kind=backtest jobs and of static_api.backtest.
LENS_CHOICES = ("off", "1m", "5m", "15m", "30m", "1h")
LENS_CHOICE_TEXT = "lens must be one of {choices}, received {received}"
LENS_FINER_TEXT = "lens={lens} is not finer than the backtest candles ({interval}): choose shorter candles"
LENS_NO_AMBIGUITY_REASON = ("Lens not used: take profit and stop loss (or a trailing stop) are required, otherwise no "
                            "candle touches two levels")
LENS_MOCK_REASON = ("Lens not used: the {lens} candles are not market data (simulated series: without a server or without Yahoo "
                    "there are no real intraday candles); the conservative rule (stop) applies")
LENS_FETCH_REASON = "Lens not used: {lens} candles not downloaded ({error}); the conservative rule (stop) applies"
LENS_EMPTY_REASON = "Lens not used: no {lens} candle in the period; the conservative rule (stop) applies"
LENS_INCOMPLETE_REASON = ("Lens not used: the downloaded {lens} candles are incomplete or unreadable (numeric high and "
                          "low are required); the conservative rule (stop) applies")
LENS_ECHO_CHARS = 40                   # value received in the choice's 422: repr cut with «…» as in dataset
LENS_ERROR_CHARS = 120                 # download error reported in LENS_FETCH_REASON
_CALENDAR_MINUTES = {"1d": 1440, "1wk": 10080, "1mo": 43200}
# `LensSpec`: dict {"requested", "frame", "reason", "period", "data_source"}, see `lens_spec`.
LensSpec = dict


def _interval_minutes(interval: str) -> int | None:
    from utils.data_fetcher import _INTERVAL_MINUTES   # here: the module stays pure at import level

    return _CALENDAR_MINUTES.get(interval, _INTERVAL_MINUTES.get(interval))


def check_lens_request(lens: str | None, interval: str, levels: dict) -> tuple[str | None, str | None]:
    """
    Requested lens (`lens`, raw text; None = absent) for a backtest with `interval` candles and `levels` exits
    (`stop_loss_pct`, `take_profit_pct`, `trailing_pct`, `trailing_channel_bars`; None or absent = off). Same
    function for the API and the site.

    Returns (lens interval to download or None, reason not to use it or None); `(None, None)` without a
    lens or with `off`. `ValueError` (422, same text in both) if the choice is not in `LENS_CHOICES` (no text
    cleaning; the received value is repeated with repr, cut to `LENS_ECHO_CHARS` characters with «…») or if the
    lens is not finer than the candles. Without take profit, or without stop loss and trailing, no candle can
    touch two levels: reason `LENS_NO_AMBIGUITY_REASON` and nothing to download.
    """
    if lens is not None and lens not in LENS_CHOICES:
        text = str(lens)
        echo = repr(text if len(text) <= LENS_ECHO_CHARS else text[:LENS_ECHO_CHARS] + "…")
        raise ValueError(LENS_CHOICE_TEXT.format(choices=list(LENS_CHOICES), received=echo))
    if lens is None or lens == "off":
        return None, None
    bar = _interval_minutes(interval)
    if bar is not None and _interval_minutes(lens) >= bar:
        raise ValueError(LENS_FINER_TEXT.format(lens=lens, interval=interval))
    levels = levels or {}
    has_stop = any(levels.get(k) is not None for k in ("stop_loss_pct", "trailing_pct", "trailing_channel_bars"))
    if levels.get("take_profit_pct") is None or not has_stop:
        return None, LENS_NO_AMBIGUITY_REASON
    return lens, None


def lens_levels(params) -> dict:
    """The exits of strategy parameters (`StrategyParams` or similar) for `check_lens_request`."""
    out = {k: getattr(params, k, None) for k in ("stop_loss_pct", "take_profit_pct", "trailing_pct")}
    if getattr(params, "trailing_channel_bars", None) is not None:     # the channel is a stop
        out["trailing_channel_bars"] = params.trailing_channel_bars
    return out


def lens_spec(requested: str, period: str, frame: pd.DataFrame | None = None, reason: str | None = None,
              data_source: str | None = None) -> dict:
    """
    `LensSpec`: `{"requested", "frame", "reason", "period", "data_source"}`. `frame` is the
    lens candles (`high` and `low` columns, UTC index without time zone like the backtest's data) or None when
    it is not used, and then `reason` says why. `period` is that of the lens candles (`max_period`).
    """
    return {"requested": requested, "frame": frame, "reason": reason, "period": period,
            "data_source": data_source if frame is not None else None}


def lens_frame(frame: pd.DataFrame) -> pd.DataFrame:
    """
    The `high` and `low` columns of the lens candles, with the index in UTC without time zone and in order.
    `ValueError("lens candles without numeric high and low")` if the columns are missing or not numeric;
    `ValueError("lens candles with an unreadable date index")` if the index is not made of dates
    (`DatetimeIndex`), has missing dates (NaT), cannot be brought to UTC or to nanoseconds (dates outside the
    nanosecond range, like the year 2500) or is not ascending after sorting. Whoever calls it answers with
    `LENS_INCOMPLETE_REASON`.
    """
    try:
        out = frame[["high", "low"]].astype(float)
    except (KeyError, ValueError, TypeError) as exc:
        raise ValueError("lens candles without numeric high and low") from exc
    try:
        index = out.index
        if not isinstance(index, pd.DatetimeIndex):
            raise TypeError(f"index {type(index).__name__} of type {index.dtype}, not dates")
        if index.hasnans:
            raise ValueError("index with missing dates (NaT)")
        if index.tz is not None:
            index = index.tz_convert("UTC").tz_localize(None)
        out.index = index.as_unit("ns")                  # like `dataset_sha256`: out of range → OutOfBoundsDatetime
        out = out.sort_index()
        if not out.index.is_monotonic_increasing:
            raise ValueError("index not increasing after sorting")
        return out
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("lens candles with an unreadable date index") from exc


def _lens_args(lens: dict | None, tail: dict) -> tuple:
    """(candles, bar duration) to pass to the engines for a `LensSpec`; (None, None) without a lens."""
    frame = lens.get("frame") if lens else None
    return (frame, tail.get("interval")) if frame is not None else (None, None)


def _lens_assumption(lens: dict) -> dict:
    """`assumptions["lens"]` from a `LensSpec`."""
    frame = lens.get("frame")
    used = frame is not None
    fmt = time_formatter(frame.index) if used and len(frame) else None
    return {"requested": lens.get("requested"), "used": used, "reason": lens.get("reason"),
            "interval": lens.get("requested"), "period": lens.get("period"),
            "data_source": lens.get("data_source") if used else None,
            "rows": int(len(frame)) if used else 0,
            "start": fmt(frame.index[0]) if fmt else None, "end": fmt(frame.index[-1]) if fmt else None,
            "sha256": dataset_sha256(frame) if used else None}


# Technical consensus filter in the backtest: `rating_filter` parameter of GET /api/backtest, of the
# kind=backtest jobs and of static_api.backtest. Costs and studies ignore it (like `lens` and `engine`).
RATING_OFF_TEXT = "filter off, no BUY skipped"
RATING_MOCK_REASON = ("Consensus filter not used: the daily candles are not market data (simulated series: without a "
                      "server or without Yahoo there are no real 1d candles); " + RATING_OFF_TEXT)
RATING_FETCH_REASON = "Consensus filter not used: 1d candles not downloaded ({error}); " + RATING_OFF_TEXT
RATING_EMPTY_REASON = "Consensus filter not used: no 1d candle downloaded; " + RATING_OFF_TEXT
RATING_INCOMPLETE_REASON = ("Consensus filter not used: the downloaded 1d candles are incomplete or unreadable (numeric "
                            "high, low and close are required); " + RATING_OFF_TEXT)
RATING_COVERAGE_REASON = ("Consensus filter not used: the downloaded 1d candles only give a consensus from {first}, after the start "
                          "of the backtest ({start}): " + RATING_OFF_TEXT)
RATING_BACKTEST_RULE = ("A BUY goes through only if the technical consensus of the closed day (day D applies from the first "
                        "bar with time ≥ D + 1 day) is allowed by the mode: not_sell = strong buy, buy "
                        "or neutral; buy = strong buy or buy. If denied, it is retried on every bar while the signal "
                        "stays at 1; missing label = no BUY. Sells, stops and open positions do not "
                        "consult it. The last bar is not filtered (pending order).")
RATING_ERROR_CHARS = 120               # download error reported in RATING_FETCH_REASON
# `RatingSpec`: dict {"mode", "frame", "reason", "daily", "data_source"}, see `rating_spec`.
RatingSpec = dict


def rating_spec(mode: str, frame: pd.DataFrame | None = None, reason: str | None = None, daily: str | None = None,
                data_source: str | None = None) -> dict:
    """
    `RatingSpec`: `{"mode", "frame", "reason", "daily", "data_source"}`. `frame` is the consensus's daily
    candles (the same bars as the backtest or downloaded, `daily` = "same_bars" or "download") or None when the filter
    is not used, and then `reason` says why.
    """
    return {"mode": mode, "frame": frame, "reason": reason if frame is None else None,
            "daily": daily if frame is not None else None, "data_source": data_source if frame is not None else None}


def rating_frame(frame: pd.DataFrame) -> pd.DataFrame:
    """
    The `high`, `low`, `close` (and `volume` if present) columns of the consensus's daily candles, as floats, with
    the index in UTC without time zone and in order. `ValueError` if missing or not numeric, or if the index is not made of dates.
    """
    try:
        cols = [c for c in ("high", "low", "close", "volume") if c in frame.columns]
        if not {"high", "low", "close"} <= set(cols):
            raise KeyError("high, low, close")
        out = frame[cols].astype(float)
    except (KeyError, ValueError, TypeError) as exc:
        raise ValueError("daily candles without numeric high, low and close") from exc
    try:
        index = out.index
        if not isinstance(index, pd.DatetimeIndex) or index.hasnans:
            raise TypeError("index is not made of dates")
        if index.tz is not None:
            index = index.tz_convert("UTC").tz_localize(None)
        out.index = index.as_unit("ns")
        out = out.sort_index()
        if not out.index.is_monotonic_increasing:
            raise ValueError("index not increasing after sorting")
        return out
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("daily candles with an unreadable date index") from exc


def rating_daily_spec(mode: str, interval: str | None, data: pd.DataFrame, source: str | None = None,
                      fetch=None) -> dict | None:
    """
    `RatingSpec` of the filter `mode` for a backtest with `interval` candles on `data`; None with `off`. With
    `interval == "1d"` the consensus candles are the same bars (`daily="same_bars"`, even if simulated). With another
    interval (intraday, but also 5d, 1wk and 1mo) `fetch()` must give `(1d candles, info)` like the bot's
    fetcher (2 years): an error, the simulated series (`info.source == "mock"` or fallback), no candle or unreadable candles
    give the spec with the reason and the filter stays off; the same if the downloaded consensus starts after the first bar
    of `data` (`RATING_COVERAGE_REASON`: the filter would silently deny every BUY of the first years). Without `fetch` (serverless site): `RATING_MOCK_REASON`.
    Never an error.
    """
    if mode == "off":
        return None
    if interval == "1d":
        try:
            return rating_spec(mode, rating_frame(data), daily="same_bars", data_source=source)
        except ValueError:
            return rating_spec(mode, reason=RATING_INCOMPLETE_REASON)
    if fetch is None:
        return rating_spec(mode, reason=RATING_MOCK_REASON)
    try:
        frame, info = fetch()
    except Exception as exc:  # noqa: BLE001 — network, Yahoo: the filter is not used
        error = f"{type(exc).__name__}: {exc}"[:RATING_ERROR_CHARS]
        return rating_spec(mode, reason=RATING_FETCH_REASON.format(error=error))
    if info.source == "mock" or getattr(info, "fallback", False):
        return rating_spec(mode, reason=RATING_MOCK_REASON)
    if frame is None or not len(frame):
        return rating_spec(mode, reason=RATING_EMPTY_REASON)
    try:
        frame = rating_frame(frame)
    except ValueError:
        return rating_spec(mode, reason=RATING_INCOMPLETE_REASON)
    first = _first_rating_day(frame)
    start = pd.Timestamp(data.index[0]) if len(data) else None
    if start is not None and start.tzinfo is not None:
        start = start.tz_convert("UTC").tz_localize(None)
    if first is None or (start is not None and first + pd.Timedelta(days=1) > start):
        return rating_spec(mode, reason=RATING_COVERAGE_REASON.format(
            first=first.date().isoformat() if first is not None else "never", start=start.date().isoformat() if start is not None else "?"))
    return rating_spec(mode, frame, daily="download", data_source=info.source)


def _first_rating_day(frame: pd.DataFrame):
    """First day of `frame` with a consensus label (at least MIN_VOTES voters), or None."""
    from strategy.rating import daily_rating_labels

    first = daily_rating_labels(frame).first_valid_index()
    return None if first is None else pd.Timestamp(first)


def _rating_assumption(rating: dict) -> dict:
    """`assumptions["rating_filter"]` from a `RatingSpec`."""
    used = rating.get("frame") is not None
    return {"mode": rating.get("mode"), "used": used, "reason": rating.get("reason"), "daily": rating.get("daily"),
            "data_source": rating.get("data_source") if used else None, "rule": RATING_BACKTEST_RULE}


COSTS_METHOD = ("Sequential breakdown: gross = same backtest without fees or slippage; "
                "fees = gross − same backtest with fees only; slippage = the rest down to net. "
                "With stops or rejected orders the parts depend on the path (costs can change exits and "
                "orders) and an item can be negative, i.e. in your favour.")


def costs_breakdown(strategy: BaseStrategy, data: pd.DataFrame, bars_per_year: int | None, result,
                    engine: str = ENGINE, trade_quantity: float = 0.0, symbol: str = "ASSET",
                    volatility: dict | None = None, lens: pd.DataFrame | None = None, lens_interval=None,
                    rating_daily: pd.DataFrame | None = None, daily: dict | None = None) -> dict:
    """
    How much of the result goes to commissions and how much to slippage, in currency and in %
    of the initial capital. `result` is the backtest with the real costs (the net); the same backtest,
    with the same engine, is redone without costs (the gross) and with commissions only. So, by
    construction, gross − commissions − slippage = net (apart from float rounding errors,
    below 1e-9 relative). Commissions and slippage are positive when they subtract.

    Without slippage the backtest with commissions only is `result` itself, and without costs the
    gross too: no extra backtest. The numbers are not rounded, so the sum comes out right. The variants use the
    same sizing (`trade_quantity`, `volatility`) and the same lens (`lens`,
    `lens_interval`) and the same consensus filter (`rating_daily`).
    """
    p = strategy.params
    capital = float(p.initial_capital)
    fee, slip = float(p.fee_bps), float(getattr(p, "slippage_bps", 0.0))

    def final(r) -> float:
        return float(r.equity_curve.iloc[-1]) if len(r.equity_curve) else capital

    def variant(fee_bps: float, slippage_bps: float) -> float:
        other = type(strategy)(replace(p, fee_bps=fee_bps, slippage_bps=slippage_bps))
        return final(run_engine(other, data, bars_per_year, engine, trade_quantity, symbol, volatility, lens,
                                lens_interval, rating_daily, daily))

    net = final(result)
    fees_only = net if slip == 0 else variant(fee, 0.0)
    gross = fees_only if fee == 0 else variant(0.0, 0.0)
    pnl = {"gross_pnl": gross - capital, "fees": gross - fees_only, "slippage": fees_only - net, "net_pnl": net - capital}
    pct = {"gross_return_pct": "gross_pnl", "fees_pct": "fees", "slippage_pct": "slippage", "net_return_pct": "net_pnl"}
    return {"method": COSTS_METHOD, "initial_capital": capital, "fee_bps": fee, "slippage_bps": slip,
            **{k: float(v) + 0.0 for k, v in pnl.items()},
            **{k: float(pnl[src] / capital * 100) + 0.0 for k, src in pct.items()}}


def run_engine(strategy: BaseStrategy, data: pd.DataFrame, bars_per_year: int | None, engine: str,
               trade_quantity: float = 0.0, symbol: str = "ASSET", volatility: dict | None = None,
               lens: pd.DataFrame | None = None, lens_interval=None, rating_daily: pd.DataFrame | None = None,
               daily: dict | None = None):
    """
    A backtest with the engine already checked by `check_engine` / `check_sizing`: `vectorized`
    (`BaseStrategy.backtest`) or `events` (`run_event_backtest` with `strict=False`, the fixed quantity
    `trade_quantity` or the fixed risk `volatility`, the symbol `symbol` in the order reasons and without order
    log, `quiet_orders`). `lens` and `lens_interval`: finer candles for the ambiguous
    bars and the duration of the backtest's bars, passed as they are to both engines (None = without a lens: same
    result as before). `rating_daily`: the daily candles of the consensus filter, passed to both
    engines only if present (with `rating_filter` on in the strategy's parameters).
    `daily`: `daily_loss_pct` and `daily_profit_pct` from `check_sizing`; with one
    on the event-driven backtest uses a new `ProtectionRisk` at every run, with the `symbol`'s calendar.
    """
    lens_kw = {"lens": lens, "lens_interval": lens_interval} if lens is not None else {}
    if rating_daily is not None:
        lens_kw["rating_daily"] = rating_daily
    if engine != "events":
        return strategy.backtest(data, bars_per_year=bars_per_year, **lens_kw)
    from backtest.event_driven import run_event_backtest   # only when needed: loads broker and pipeline
    from execution.broker import quiet_orders

    risk = None
    if daily:
        from core.pipeline import ProtectionRisk
        try:
            from utils.market_calendar import exchange_for
            calendar = exchange_for(symbol)
        except ImportError:                         # without the calendars module: UTC date
            calendar = None
        risk = ProtectionRisk(daily_loss_pct=daily["daily_loss_pct"], daily_profit_pct=daily["daily_profit_pct"],
                              calendar=calendar)
    with quiet_orders():
        return run_event_backtest(strategy, data, symbol=symbol, trade_quantity=trade_quantity, risk=risk,
                                  bars_per_year=bars_per_year, strict=False, volatility=volatility, **lens_kw)


def backtest_response(strategy: BaseStrategy, data: pd.DataFrame, bars_per_year: int | None, tail: dict,
                      engine: str = "auto", trade_quantity: float = 0.0, costs: bool = False,
                      sizing: dict | None = None, lens: dict | None = None, rating: dict | None = None) -> dict:
    """
    Complete response of `/api/backtest` (API and serverless site): result of the chosen
    engine, common fields (`tail`) and `report` (with `relative_metrics`, `risk_profile` and `monthly_summary`,
    which thus also reach the jobs and the serverless site identical). The event-driven backtest runs with `strict=False`
    (signals computed once: equal to `strict` for strategies without look-ahead, which
    `tests/test_lookahead.py` verifies), with the fixed quantity `trade_quantity` (0 = share), with the
    request's symbol (in the order reasons) and without order log (`quiet_orders`):
    the backtest's broker must not fill the bot's log. `costs` (parameter `costs_breakdown`)
    asks for the cost detail, which costs up to two extra backtests: without it, `costs_breakdown` is None.
    `sizing`: the requested sizing, optional keys `sizer`, `risk_pct`, `atr_mult`,
    `atr_window` (missing = defaults of `check_sizing`), checked with `check_sizing`.
    `lens`: the `LensSpec` of the requested lens (`lens_spec`) or None; with its candles (`frame`)
    the backtest uses them for the ambiguous bars, with bar duration `tail["interval"]`, and `assumptions["lens"]`
    describes the lens (even when it is not used, with the reason). Without it, no new key.
    `rating`: the `RatingSpec` of the consensus filter (`rating_daily_spec`) or None. With the filter on in the
    strategy's parameters and `rating` None it is computed here (`rating_daily_spec` without downloading: daily = same
    bars, intraday = `RATING_MOCK_REASON`). Without usable daily candles the backtest runs with the filter off and
    `assumptions["rating_filter"]` gives the reason; off, no new key.
    """
    engine, spec = check_sizing(engine, trade_quantity, **(sizing or {}))
    symbol = str(tail.get("symbol") or "ASSET")
    mode = getattr(strategy.params, "rating_filter", "off")
    rating_daily = None
    if mode != "off":
        if rating is None:
            rating = rating_daily_spec(mode, tail.get("interval"), data, tail.get("data_source"))
        rating_daily = rating.get("frame")
        if rating_daily is None:
            strategy = type(strategy)(replace(strategy.params, rating_filter="off"))
    result = run_engine(strategy, data, bars_per_year, engine, spec["trade_quantity"], symbol, spec["volatility"],
                        *_lens_args(lens, tail), rating_daily, spec.get("daily"))
    out = event_to_dict(result, data.index) if engine == "events" else result.to_dict()
    out.update(tail)
    out.update(report(result, tail, bars_per_year, data, engine=engine, strategy=strategy,
                      trade_quantity=spec["trade_quantity"], costs=costs, sizing=spec, lens=lens,
                      rating=rating, rating_daily=rating_daily))
    return out


def report(result, tail: dict, bars_per_year: int | None, data: pd.DataFrame, engine: str = ENGINE,
           strategy: BaseStrategy | None = None, trade_quantity: float = 0.0, costs: bool = False,
           sizing: dict | None = None, lens: dict | None = None, rating: dict | None = None,
           rating_daily: pd.DataFrame | None = None) -> dict:
    """
    The fields to add to the `/api/backtest` response (API and serverless site): assumptions, Buy & Hold
    metrics, chart bars, monthly returns (`monthly_returns`), metrics relative to Buy & Hold
    (`relative_metrics`), risk profile (`risk_profile`), month summary (`monthly_summary`,
    computed on the already finished result, without touching the metrics) and the cost detail
    (`costs_breakdown`): only if requested (`costs`) and with the strategy, because it redoes the backtest without costs;
    otherwise None. `sizing` is the spec from `check_sizing`: the cost variants use the same sizing.
    `lens` is the `LensSpec` or None: the cost variants use the same lens. `rating` is the
    `RatingSpec` or None and `rating_daily` its candles: the cost variants use the same filter.
    """
    capital = float(strategy.params.initial_capital) if strategy is not None else float(result.metrics["initial_capital"])
    out = {"assumptions": backtest_assumptions(result, tail, bars_per_year, data, engine, lens=lens, rating=rating),
           "benchmark_metrics": benchmark_metrics(result),
           "bars": price_bars(result, data, strategy),
           "monthly_returns": monthly_returns(result.equity_curve, capital, _benchmark_curve(result))}
    # New keys, computed on the already finished result.
    out["relative_metrics"] = relative_metrics(result)
    out["risk_profile"] = risk_profile(result, out["benchmark_metrics"])
    out["monthly_summary"] = monthly_summary(out["monthly_returns"])
    out["costs_breakdown"] = (costs_breakdown(strategy, data, bars_per_year, result, engine, trade_quantity,
                                              str(tail.get("symbol") or "ASSET"), (sizing or {}).get("volatility"),
                                              *_lens_args(lens, tail), rating_daily, (sizing or {}).get("daily"))
                              if costs and strategy is not None else None)
    if strategy is not None and (lines := trade_levels(result, data, strategy)) is not None:
        out["trade_levels"] = lines                     # only with exit levels on: otherwise the earlier JSON
    return out


# Values of a boolean parameter as FastAPI (pydantic) accepts them, case-insensitive.
FLAG_TRUE = frozenset({"true", "1", "yes", "on", "t", "y"})
FLAG_FALSE = frozenset({"false", "0", "no", "off", "f", "n"})


def parse_flag(raw, name: str, default: bool = False) -> bool:
    """A boolean query parameter (`costs_breakdown`): same values as FastAPI, ValueError for the others."""
    if raw is None:
        return default
    if isinstance(raw, bool):
        return raw
    text = str(raw).lower()          # no strip: like FastAPI, " true" is an error
    if text in FLAG_TRUE:
        return True
    if text in FLAG_FALSE:
        return False
    raise ValueError(f"{name} must be true or false, received {str(raw)[:40]!r}")


# ------------------------------------------------- Repeatable data
# `dataset` parameter of /api/backtest, /costs, /holdout, /monte-carlo, /signal-study, /grid (and of the jobs
# POST /api/jobs, which use the same parameters) and of the serverless site's functions
# (`static_api.backtest`, `costs`; `studies.holdout`, `monte_carlo`, `signal_study`, `grid`).
#
# * Value: the `assumptions.dataset_sha256` fingerprint of a response (`dataset_sha256`), 64 characters
#   hexadecimal; spaces at the edges removed, upper case turned to lower case; empty = absent.
# * The response has NO new keys: with the same data it is identical, byte for byte, to the one without dataset.
# * Rule (same for API and site; the site does not have step 1):
# 1. on the server, if the data archive (`utils/dataset_store.py`) has that fingerprint for the same
# symbol (uppercase), interval and period already resolved, that data and its `data_source` are used,
# without downloading anything;
# 2. otherwise the data is loaded as without dataset (cache, Yahoo; on the site the snapshot or the mock):
# if their fingerprint coincides, they are used;
# 3. otherwise 404 in the API (`detail` = DATASET_GONE) and `DatasetUnavailableError` on the site, with the
# same text.
# * 422 errors, same text for API and site (ValueError on the site):
# - format: DATASET_FORMAT_TEXT (beyond DATASET_MAX_TEXT characters it is rejected without further reading);
# - several symbols (/api/backtest/multi and `studies.multi`, also `studies.multi_symbols`): DATASET_MULTI_TEXT.
DATASET_RE = re.compile(r"[0-9a-f]{64}")
DATASET_MAX_TEXT = 300                 # characters of the received value: beyond that, error before any other reading
_DATASET_ECHO = 40                     # characters of the value repeated in the message (like studies._echo)
DATASET_FORMAT_TEXT = ("dataset must be a SHA-256 fingerprint of 64 hexadecimal characters (0-9, a-f), "
                                              "received {received}")
DATASET_MULTI_TEXT = "dataset does not apply with several symbols: each symbol has its own data; remove dataset."
DATASET_GONE = ("Data with fingerprint {short}… not available for {symbol} {interval} {period}: it is not among "
                "the saved ones and today's data are different (on the server saved data are lost on every "
                "update and the least used are removed beyond the limit; the serverless site only has "
                "today's snapshot). Re-run the backtest without dataset to use today's data.")


class DatasetUnavailableError(LookupError):
    """
    The data with the requested fingerprint is no longer there. The API answers 404 with the text
    DATASET_GONE; the serverless site raises this exception with the same text. It is not a ValueError,
    so whoever translates ValueErrors into 422 (`main.run_job`) does not confuse it. The 404 status on the site's
    page depends on the map in `staticGet` of templates/dashboard.html, which recognizes the name
    of the class; `status_code` is only a hint for whoever handles it in Python.
    """

    status_code = 404


def _dataset_echo(text: str) -> str:
    return repr(text if len(text) <= _DATASET_ECHO else text[:_DATASET_ECHO] + "…")


def parse_dataset(raw) -> str | None:
    """
    Value of the `dataset` parameter: lowercase fingerprint, or None if missing or empty.
    ValueError (422) with DATASET_FORMAT_TEXT if it is not 64 hexadecimal characters; beyond
    DATASET_MAX_TEXT characters it is rejected at once, repeating only the first 40.
    """
    if raw is None:
        return None
    text = str(raw)
    if len(text) > DATASET_MAX_TEXT:
        raise ValueError(DATASET_FORMAT_TEXT.format(received=_dataset_echo(text[:_DATASET_ECHO + 1])))
    text = text.strip()
    if not text:
        return None
    value = text.lower()
    if not DATASET_RE.fullmatch(value):
        raise ValueError(DATASET_FORMAT_TEXT.format(received=_dataset_echo(text)))
    return value


def dataset_gone_text(sha: str, symbol: str, interval: str, period: str) -> str:
    """Text of the 404 (API) and of `DatasetUnavailableError` (site): the same in both cases."""
    return DATASET_GONE.format(short=sha[:12], symbol=symbol, interval=interval, period=period)


def check_dataset(requested: str | None, data: pd.DataFrame, symbol: str, interval: str, period: str) -> None:
    """
    With `requested` (already passed through `parse_dataset`) the loaded data must have
    that fingerprint, otherwise `DatasetUnavailableError`. Without `requested` it does nothing.
    """
    if requested is not None and dataset_sha256(data) != requested:
        raise DatasetUnavailableError(dataset_gone_text(requested, symbol, interval, period))


# ------------------------------------------------ Strategy by name
# `strategy` parameter of /api/backtest, /api/backtest/costs, the studies, the jobs and the serverless site,
# and catalog of GET /api/strategies. Same function for API and site: same error texts.
MA_ONLY_STUDIES = ("holdout", "grid")             # they search moving-average pairs: only moving_average_crossover
_STUDY_KINDS = ("holdout", "monte-carlo", "signal-study", "grid", "multi")
# Integers like the API's `int` Query (pydantic, from text): sign, ASCII digits with «_» between digits, at most a
# decimal part of zeros only (like static_api._INT_TEXT).
_STRATEGY_INT_RE = re.compile(r"[+-]?[0-9](?:_?[0-9])*(?:\.0+)?")
_STRATEGY_MAX_TEXT = 300                           # characters: beyond that, error before int() and float()


def _strategy_echo(raw):
    """Value received in the messages: a text beyond 40 characters is truncated with «…»."""
    return raw[:40] + "…" if isinstance(raw, str) and len(raw) > 40 else raw


def _strategy_field(spec, raw):
    """A specific field from the request (text or number), converted and checked with its ParamSpec."""
    from strategy.quant_model import STRATEGY_INT_TEXT, STRATEGY_NUMBER_TEXT

    text = str(raw).strip()
    if spec.kind == "choice":
        return spec.check(text)                    # case-sensitive; a long value is truncated in the message
    if spec.kind == "int":
        if len(text) > _STRATEGY_MAX_TEXT or not _STRATEGY_INT_RE.fullmatch(text):
            raise ValueError(STRATEGY_INT_TEXT.format(field=spec.name, raw=_strategy_echo(raw)))
        value = int(text.split(".")[0])
    else:
        try:
            if len(text) > _STRATEGY_MAX_TEXT or not text.isascii():
                raise ValueError(text)
            value = float(text)
        except ValueError as exc:
            raise ValueError(STRATEGY_NUMBER_TEXT.format(field=spec.name)) from exc
    return spec.check(value)


def parse_strategy_query(raw, common: dict, mapped=None, defaults=None):
    """
    Parameters of the strategy chosen by the request; returns the parameters dataclass.

    1. `raw["strategy"]`: None or absent = DEFAULT_STRATEGY; no text cleaning; unknown →
       ValueError STRATEGY_CHOICE_TEXT.
    2. «Strategy» fields = keys of `raw` among `all_strategy_fields()` (None = absent), plus those of
       `mapped` already converted by the caller (SMA windows: pydantic Query in the API, `_int` on the site; None =
       absent). `mapped` wins over `raw`.
    3. The chosen strategy's fields are converted with its `param_specs` (texts «must be an integer»,
       «must be a number», «must be between …»); missing = `defaults[name][field]` or the dataclass's defaults.
    4. A field of another strategy reaches `make_strategy`, which rejects it with STRATEGY_FIELDS_TEXT (even
       `rsi_window` without `strategy`: no moving-average backtest silently ignoring a parameter).
    5. `make_strategy(name, {**common, **fields})`: the `__post_init__` constraints pass through as they are.
    """
    from strategy.quant_model import DEFAULT_STRATEGY, all_strategy_fields, make_strategy, strategy_class

    name = raw.get("strategy")
    name = DEFAULT_STRATEGY if name is None else name
    cls = strategy_class(name)
    mapped = {k: v for k, v in dict(mapped or {}).items() if v is not None}
    given = {k: v for k, v in raw.items() if k in all_strategy_fields() and v is not None}
    given.update(mapped)
    own = dict((defaults or {}).get(name) or {})
    values = {}
    for spec in cls.param_specs:
        if spec.name in mapped:
            values[spec.name] = mapped[spec.name]
        elif spec.name in given:
            values[spec.name] = _strategy_field(spec, given[spec.name])
        elif spec.name in own:
            values[spec.name] = own[spec.name]
    foreign = {k: v for k, v in given.items() if k not in values}
    return make_strategy(name, {**common, **values, **foreign}).params


def strategies_response(defaults=None) -> dict:
    """
    JSON of GET /api/strategies, the same on the site (`static_api.strategies`): default
    strategy and, for every registered strategy, name, label, description, studies that accept it and
    specific parameters with type, limits (a `choice` has its `choices` instead) and default (`defaults[name]`
    if present, otherwise the dataclass).
    """
    import dataclasses

    from strategy.quant_model import DEFAULT_STRATEGY, StrategyParams, strategy_class, strategy_names

    out = []
    for name in strategy_names():
        cls = strategy_class(name)
        base = {f.name: f.default for f in dataclasses.fields(cls.params_class)}
        own = dict((defaults or {}).get(name) or {})
        cast = {"int": int, "float": float}
        params = [{"name": s.name, "label": s.label, "type": s.kind, "choices": list(s.choices),
                   "default": own.get(s.name, base[s.name])} if s.kind == "choice" else
                  {"name": s.name, "label": s.label, "type": s.kind, "min": cast[s.kind](s.lo),
                   "max": cast[s.kind](s.hi), "min_open": bool(s.lo_open), "max_open": bool(s.hi_open),
                   "default": cast[s.kind](own.get(s.name, base[s.name]))}
                  for s in cls.param_specs]
        studies = [k for k in _STUDY_KINDS if cls.params_class is StrategyParams or k not in MA_ONLY_STUDIES]
        out.append({"name": name, "label": cls.label, "description": cls.description, "studies": studies,
                    "params": params})
    return {"default": DEFAULT_STRATEGY, "strategies": out}
