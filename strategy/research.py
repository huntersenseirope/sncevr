# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""
strategy/research.py
====================
Studies to validate a strategy without fooling yourself:

* `cost_sensitivity`: reruns the same backtest with multiplied commissions
  and extra slippage on the execution price («costs × slippage» table for the dashboard), with the
  pairs of scenarios between which the return changes sign.
* `walk_forward`: chooses the parameters **only** on the training, freezes them and
  tests them out-of-sample; a final period (`holdout_bars`) stays out of every
  training and every fold.
* `holdout_validation` and `jesse_score`: a training/test split, choice on the
  training with Jesse's score and a warning if the test gets worse.
  Both accept `min_round_trips` (minimum closed trades on the training), candidates of different
  strategies (`"strategy"` key) and `select="eb"` (Empirical Bayes correction of the winner).
* `signal_study`: fixed-horizon returns after each signal entry,
  against the same measure on all the bars.
* `signal_confusion`: 2×2 table of the signal as a fixed-horizon «rises / does not rise» forecast,
  with a threshold equal to the round-trip cost.
* `monte_carlo`: shuffles or resamples the closed trades, percentiles of
  final return and drawdown.
* `gap_study` and `gap_pool`: after an opening with a strong drop or rise relative to the previous close, the
  open → close outcome of the same day (costs included) against that of all days.

Sources, logic only or rewritten from scratch (no code copied):

* `walk_forward` and the windows: Vibe-Trading's (HKUDS) Research Lab,
  `agent/src/research_lab/studies.py` (commit 597d902, 23/11/2026): same rules
  (test windows that start without a position and liquidate at the end, stable choice
  on equal scores, reserved final period), rewritten on QTS's vectorized backtest.

      Copyright (c) 2026 Vibe-Trading Contributors — MIT License
      https://github.com/HKUDS/Vibe-Trading/blob/main/LICENSE

* `jesse_score`, `holdout_validation` and `monte_carlo`: Jesse,
  `jesse/modes/optimize_mode/fitness.py` and `jesse/research/monte_carlo/`
  (commit 54f9922, 30/11/2026), formulas and idea rewritten from scratch.

      Copyright (c) 2020 Jesse.Trade — MIT License
      https://github.com/jesse-ai/jesse/blob/master/LICENSE

* `signal_study`: from the signal backtest of the TradeTracer app
  (ai.tradetracer.app 1.1, static analysis of 24/11/2026): logic only.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field, fields, replace
from typing import Iterable, Sequence

import numpy as np
import pandas as pd

from strategy.metrics import time_formatter
from strategy.optimization import (  # noqa: F401 (eb_shrink and _trade_stats can also be imported from here)
    NOT_ENOUGH_TRADES,
    NotEnoughTrades,
    _trade_stats,
    apply_eb,
    check_min_round_trips,
    check_select,
    eb_best,
    eb_eligible,
    eb_empty_pool,
    eb_order_key,
    eb_raw,
    eb_shrink,
    sample_fields,
)
from strategy.quant_model import (
    COMMON_PARAM_FIELDS,
    BaseStrategy,
    StrategyParams,
    check_bps,
    check_close,
    check_execution,
    channel_floor,
    check_position_size,
    compute_metrics,
    exit_bars,
    exit_levels,
    position_path,
    position_returns,
    scale_exposure,
    strategy_class,
    strategy_from_params,
    strategy_specific_fields,
)

_OBJECTIVES = {"sharpe": "sharpe_ratio", "total_return": "total_return_pct"}


# ============================================================ Costs
def cost_sensitivity(
    strategy: BaseStrategy,
    data: pd.DataFrame,
    fee_multipliers: Sequence[float] = (1, 2, 3),
    slippage_bps: Sequence[float] = (0, 5),
    bars_per_year: int | None = None,
) -> dict:
    """
    Same backtest with different costs.

    Each scenario uses `fee_bps × multiplier` as commission and the strategy's
    `slippage_bps` + the scenario's as slippage on the
    execution price (more expensive purchases, lower sales), no longer added
    to the commission. In every row `slippage_bps` is the scenario's,
    `total_slippage_bps` the one actually applied (base + scenario) and
    `effective_cost_bps` = commission + `total_slippage_bps`, per change of
    position. Without stops the positions do not change with the costs, so the
    number of trades stays the same in all the scenarios. With stop loss, take
    profit or trailing stop slippage moves the executed entry price and
    with it the exit levels: mostly the exits by reason change,
    while `num_trades` changes by at most 1 (every stretch with signal at 1 gives
    a BUY and, if closed, a SELL; only the last trade can be closed by a
    stop in one scenario and stay open in another).
    """
    base = strategy.params
    rows = []
    for slip in slippage_bps:
        for mult in fee_multipliers:
            if mult < 0 or slip < 0:
                raise ValueError("Multipliers and slippage must be >= 0.")
            fee = base.fee_bps * mult
            slippage = float(getattr(base, "slippage_bps", 0.0)) + slip
            cost = fee + slippage
            variant = type(strategy)(replace(base, fee_bps=fee, slippage_bps=slippage))
            m = variant.backtest(data, bars_per_year=bars_per_year).metrics
            rows.append({
                "name": f"fee×{mult:g} + {slip:g} bps",
                "fee_multiplier": mult,
                "slippage_bps": slip,
                "total_slippage_bps": round(slippage, 4),
                "effective_cost_bps": round(cost, 4),
                **{k: m[k] for k in ("total_return_pct", "cagr_pct", "sharpe_ratio", "max_drawdown_pct",
                                     "num_trades", "buy_and_hold_return_pct", "bars_per_year")},
            })

    # Only observed sign changes between neighboring scenarios, never an interpolated break-even.
    brackets = []
    for slip in sorted({r["slippage_bps"] for r in rows}):
        ordered = sorted((r for r in rows if r["slippage_bps"] == slip), key=lambda r: r["fee_multiplier"])
        for left, right in zip(ordered, ordered[1:]):
            a, b = left["total_return_pct"], right["total_return_pct"]
            if a * b <= 0 and a != b:
                brackets.append({"slippage_bps": slip,
                                 "fee_multiplier_interval": [left["fee_multiplier"], right["fee_multiplier"]]})
    return {
        "rows": rows,
        "break_even_brackets": brackets,
        "break_even_method": "observed_sign_change_only",
        "ranking": [r["name"] for r in sorted(rows, key=lambda r: r["total_return_pct"], reverse=True)],
    }


# ======================================================= Windows
@dataclass
class WindowResult:
    returns: pd.Series        # strategy return per bar of the window
    positions: pd.Series      # position held per bar (0 on the first bar)
    turnover: pd.Series       # position changes, including the final liquidation
    close: pd.Series
    asset_returns: pd.Series  # Buy & Hold return per bar of the window (0 on the first)
    prices: pd.Series         # execution price per bar (counts where the position changes)
    exit_slippage: float = 0.0  # slippage (fraction) on the end-of-window liquidation
    exit_reason: dict = field(default_factory=dict)  # protective exits {bar: reason}
    same_bar: dict = field(default_factory=dict)     # entry and exit on the same bar {bar: entry price}


def window_returns(strategy: BaseStrategy, data: pd.DataFrame, start: int, stop: int) -> WindowResult:
    """
    Strategy returns on the bars `[start, stop)`.

    The indicators use the history from the start of the data (warm-up) but
    **no** bar from `stop` on. The window starts without a position and
    closes the position at the close of the last bar, paying the costs of both
    operations (like Vibe-Trading's test folds). Returns and prices
    come from `position_returns`, the same formula as the backtest: position at
    t = signal of t-1, executed at the open of t (`execution="next_open"`) or at the
    close of t-1 (`"close"`). `asset_returns` is the window's Buy & Hold
    with the same rules: it buys on the second bar (same execution,
    commission and entry slippage) and does not sell.

    With `position_size_pct` < 100 the returns are computed at 100%,
    final liquidation included, and then go through `scale_exposure`: at every
    BUY that share of the cash is invested, without rebalancing, as in the
    backtest. Buy & Hold stays at 100%.

    The parameters' stop loss, take profit and trailing stop apply here too:
    the position comes from `position_path`, as in the backtest (`positions` is
    the effective one), and the final liquidation concerns only a position
    still open.
    """
    if not 0 <= start < stop <= len(data):
        raise ValueError(f"Invalid window: [{start}, {stop}) over {len(data)} bars.")
    p = strategy.params
    execution = check_execution(getattr(p, "execution", "next_open"))
    sig = strategy.generate_signals(data.iloc[:stop])
    if execution == "next_open" and "open" not in sig.columns:
        raise ValueError("With execution='next_open' the 'open' column is required; without open use execution='close'.")
    held = sig["signal"].shift(1).fillna(0.0).astype(float).iloc[start:stop].copy()
    held.iloc[0] = 0.0
    close = sig["close"].iloc[start:stop]
    open_ = sig["open"].iloc[start:stop] if "open" in sig.columns else None
    slippage = float(getattr(p, "slippage_bps", 0.0))
    levels = exit_levels(p)
    channel_kw = {}
    if "trailing_channel_bars" in levels and "high" in sig.columns and "low" in sig.columns:
        # Channel trailing: minimum of the last N bars from bar 0 of `data.iloc[:stop]`, not from the
        # stretch [start, stop) alone: as in the backtest.
        _, _, lo_full = exit_bars(sig["close"].to_numpy(dtype=float),
                                  sig["open"].to_numpy(dtype=float) if "open" in sig.columns else None,
                                  sig["high"].to_numpy(dtype=float), sig["low"].to_numpy(dtype=float))
        channel_kw["channel_floor"] = channel_floor(lo_full, levels["trailing_channel_bars"])[start:stop]
    path = position_path(close, open_, held, p.fee_bps, execution, slippage,
                         high=sig["high"].iloc[start:stop] if "high" in sig.columns else None,
                         low=sig["low"].iloc[start:stop] if "low" in sig.columns else None, **levels, **channel_kw)
    returns, turnover, prices, held = path.returns, path.turnover.copy(), path.price, path.held
    entries = path.entries                     # before the liquidation, which touches the turnover
    # The window's Buy & Hold, as in the backtest: it buys on the second bar with the same
    # execution rule, entry commission and slippage, and does not sell.
    bench_held = pd.Series(1.0, index=close.index)
    bench_held.iloc[0] = 0.0
    asset_ret, _, _ = position_returns(close, open_, bench_held, p.fee_bps, execution, slippage)
    # Liquidation at the end of the window: sale at the close of the last bar, with commission and slippage.
    last = abs(held.iloc[-1])
    turnover.iloc[-1] += last
    returns.iloc[-1] = (1 + returns.iloc[-1]) * (1 - slippage / 10_000 * last) * (1 - p.fee_bps / 10_000 * last) - 1
    exposure = check_position_size(getattr(p, "position_size_pct", 100.0)) / 100
    if exposure != 1.0:
        returns = pd.Series(scale_exposure(returns.to_numpy(), entries, exposure), index=returns.index)
    return WindowResult(returns=returns, positions=held, turnover=turnover, close=close, asset_returns=asset_ret,
                        prices=prices, exit_slippage=slippage / 10_000, exit_reason=path.exit_reason,
                        same_bar=path.same_bar)


def _window_trades(w: WindowResult) -> pd.DataFrame:
    """
    Trades of the window: one row for every change of the held position,
    on the execution bar and at the executed price P_t (the bar's open with
    `next_open`). The end-of-window liquidation happens at the close of the last
    bar, less slippage. `reason` is the reason (`signal` or that of the protective
    exit); a trade opened and closed on the same bar gives BUY and SELL.
    """
    held = w.positions.to_numpy()
    prev = np.concatenate(([0.0], held[:-1]))
    prices = w.prices.to_numpy()
    rows = [(i, 0 if held[i] > prev[i] else 1, "BUY" if held[i] > prev[i] else "SELL", prices[i],
             w.exit_reason.get(i, "signal") if held[i] < prev[i] else "signal")
            for i in np.flatnonzero(held != prev)]
    for i, p_in in w.same_bar.items():
        rows += [(i, 0, "BUY", p_in, "signal"), (i, 1, "SELL", prices[i], w.exit_reason[i])]
    rows.sort(key=lambda r: (r[0], r[1]))
    rows = [(w.close.index[r[0]],) + r[2:] for r in rows]
    if held[-1] > 0:
        rows.append((w.close.index[-1], "SELL", w.close.iloc[-1] * (1 - w.exit_slippage), "signal"))
    idx = pd.DatetimeIndex([r[0] for r in rows], name=w.close.index.name)
    return pd.DataFrame({"side": [r[1] for r in rows], "price": [r[2] for r in rows],
                         "reason": [r[3] for r in rows]}, index=idx)


def _window_metrics(strategy: BaseStrategy, data: pd.DataFrame, start: int, stop: int,
                    bars_per_year: int | None) -> tuple[dict, pd.Series]:
    w = window_returns(strategy, data, start, stop)
    p = strategy.params
    equity = p.initial_capital * (1 + w.returns).cumprod()
    m = compute_metrics(
        strategy_returns=w.returns, asset_returns=w.asset_returns, equity=equity,
        trades=_window_trades(w), initial_capital=p.initial_capital, risk_free_rate=p.risk_free_rate,
        bars_per_year=bars_per_year, fee_bps=p.fee_bps, positions=w.positions,
    )
    return m, w


EB_NOTE = "Nearby candidates are correlated: the correction is an indication, it is not exact"
SELECTION_NOTE = "More candidates make the training score more optimistic: only the test counts"


def _candidate_strategy(strategy_cls: type[BaseStrategy] | None, base, c: dict) -> BaseStrategy:
    """
    Strategy of the candidate `c` (changes to `base`). Without the `"strategy"` key it is `strategy_cls`
    (if None, the strategy of `base`'s parameters) with `replace(base, **c)`: as it has always been. With
    `"strategy": name` it is the class registered under that name (ValueError with the list if
    unknown) and the rest of `c` changes its default parameters: from `base` it takes only the common fields
    (capital, costs, execution, share, exits), never the specific parameters of its strategy. A field that does
    not belong to the candidate is a ValueError.
    """
    if "strategy" not in c:
        unknown = sorted(str(k) for k in c if k not in {f.name for f in fields(base)})
        if unknown:
            raise ValueError(f"candidate: unknown parameters {unknown} for {type(base).__name__}")
        cls = strategy_cls if strategy_cls is not None else type(strategy_from_params(base))
        return cls(replace(base, **c))
    name = c["strategy"]
    cls = strategy_class(name)                                  # ValueError with the valid names
    rest = {k: v for k, v in c.items() if k != "strategy"}
    allowed = strategy_specific_fields(name)
    wrong = sorted(str(k) for k in rest if k not in allowed)
    if wrong:
        raise ValueError(f"candidate with strategy={name}: fields not allowed {wrong}; allowed: {sorted(allowed)} "
                         f"(the common fields come from base_params)")
    return cls(cls.params_class(**{f: getattr(base, f) for f in COMMON_PARAM_FIELDS}, **rest))


def _eb_trades(strategy: BaseStrategy, window: WindowResult) -> tuple[int, float | None, float | None]:
    """(n, mean, standard error) of the closed trades of the window, in percentage points."""
    return _trade_stats(_window_trades(window), None, strategy.params.fee_bps)


def _eb_block(info: dict, row: dict, test_avg_trade_pct: float | None) -> dict:
    """`eb` block of a fold or of the holdout: group, chosen one (raw, corrected, reduction) and average return per test trade."""
    e = row["eb"]
    return {"m_pct": info["m_pct"], "tau2": info["tau2"], "pool": info["pool"], "chosen_raw_pct": e["raw_pct"],
            "chosen_shrunk_pct": e["shrunk_pct"], "chosen_reduction_pct": e["reduction_pct"],
            "test_avg_trade_pct": test_avg_trade_pct, "note": EB_NOTE}


def _strategy_counts(names: Sequence[str], chosen: Sequence[str]) -> dict:
    """How many times each candidate strategy was chosen (in the order they appear), zero included."""
    return {n: sum(c == n for c in chosen) for n in dict.fromkeys(names)}


def _longest_warmup(strategy_cls: type[BaseStrategy] | None, base: StrategyParams,
                    candidates: list[dict]) -> tuple[int, dict]:
    """Longest warm-up among the candidates and the candidate that has it (the first on ties)."""
    warmups = [int(_candidate_strategy(strategy_cls, base, c).warmup_bars()) for c in candidates]
    i = int(np.argmax(warmups))
    return warmups[i], candidates[i]


# ===================================================== Walk-forward
def walk_forward(
    strategy_cls: type[BaseStrategy] | None,
    data: pd.DataFrame,
    candidates: Iterable[dict],
    train_bars: int,
    test_bars: int,
    holdout_bars: int = 0,
    max_folds: int = 5,
    objective: str = "sharpe",
    training: str = "rolling",
    base_params: StrategyParams | None = None,
    bars_per_year: int | None = None,
    *,
    min_round_trips: int = 0,
    select: str = "score",
) -> dict:
    """
    Choice of the parameters on the training, then out-of-sample test with frozen parameters.

    `strategy_cls` can be None: the strategy is that of `base_params`' parameters. A candidate can have the
    key `"strategy"` (registered name): then every fold also chooses the strategy, with its default
    parameters plus the common fields of `base_params` (the warm-up is the longest among the strategies). Only in
    that case every fold has `chosen_strategy` and the response `strategy_counts` (folds won by each strategy),
    `candidates_count` and `selection_note`; without the key nothing changes.

    `min_round_trips` (0 = off, at most 500): in every fold the combinations with fewer closed trades on
    the training are `excluded` (with `excluded_reason`), stay in the list and cannot be chosen; the best of the
    others wins. If in a fold no combination reaches the threshold, `NotEnoughTrades` stops the whole
    walk-forward (no test). Every training row has `round_trips` and `sample_warning` (fewer than 30 closed
    trades); the choice stays on the training only.

    `select`: "score" (default) chooses by score; "eb" chooses, among the non-excluded combinations
    with at least 2 closed trades and per-trade deviation > 0, the one with the highest corrected average return
    per trade (`eb_shrink` on the closed trades of that fold's training; on ties the first). With "eb" the choice
    follows the average return per trade, not the Sharpe: the score stays in every row. Every training row has
    `eb` (raw, standard error, corrected, reduction, n; None if n < 2 or deviation 0), every fold the `eb` block
    (`m_pct`, `tau2`, `pool`, raw/corrected/reduction of the chosen one, `test_avg_trade_pct` of the fold's test,
    `note`) and the response `select`. No combination in the group: `NotEnoughTrades` or `NoTradeSpread`
    (`optimization.eb_empty_pool`). Without "eb" none of this.

    As in `holdout_validation`, in every fold all the candidates are evaluated on the
    same stretch of the training, from `training_evaluated_from`: max(start of the
    training, bar where the candidate with the longest warm-up is ready,
    `warmup_bars()`). The indicators use the previous history, which does not enter
    the metrics: long windows do not pay for flat warm-up bars.
    Something changes in every fold whose training starts before the slowest candidate
    is ready and, with `training="expanding"` (training always from bar
    0), in all the folds; a «rolling» fold that starts later stays as it was. If a
    training has fewer than 2 evaluable bars left it is an error. `training_start` stays
    the start of the training data; the test does not change.

    `candidates` is a list of changes to `base_params` (e.g. `{"short_window": 10,
    "long_window": 50}`). For every fold the candidate with the best score
    (`objective`) on the training wins; on ties the first in the list wins. The test
    period never takes part in the choice. With `holdout_bars > 0` the last bars are
    the final period: no fold uses them, and it is evaluated only once at the end
    with parameters chosen on the bars that precede it.
    """
    if objective not in _OBJECTIVES:
        raise ValueError(f"objective must be one of {sorted(_OBJECTIVES)}")
    if training not in {"rolling", "expanding"}:
        raise ValueError("training must be 'rolling' or 'expanding'")
    if min(train_bars, test_bars) <= 0 or holdout_bars < 0 or max_folds < 1:
        raise ValueError("train_bars and test_bars must be > 0, holdout_bars >= 0, max_folds >= 1.")
    min_round_trips = check_min_round_trips(min_round_trips)
    check_select(select)
    candidates = [dict(c) for c in candidates]
    if not candidates:
        raise ValueError("At least one candidate is required.")
    base = base_params or StrategyParams()
    for c in candidates:                     # invalid parameters: error right away
        _candidate_strategy(strategy_cls, base, c)
    multi = any("strategy" in c for c in candidates)

    n = len(data)
    limit = n - holdout_bars
    if limit < train_bars + test_bars:
        raise ValueError("Too few bars for training, test and the held-out final period.")
    boundaries = list(range(train_bars, limit - test_bars + 1, test_bars))[:max_folds]
    key = _OBJECTIVES[objective]
    idx = data.index
    fmt = time_formatter(idx)        # date only with daily bars, date and time intraday
    warmup, slowest = _longest_warmup(strategy_cls, base, candidates)

    def fit_and_test(boundary: int, end: int) -> tuple[dict, WindowResult]:
        start = 0 if training == "expanding" else boundary - train_bars
        first = max(start, warmup)               # same stretch evaluated for all the candidates
        if boundary - first < 2:
            left = max(boundary - first, 0)
            raise ValueError(f"Candidate {slowest} cannot be evaluated on the training {fmt(idx[start])} – "
                                                          f"{fmt(idx[boundary - 1])} ({boundary - start} bars): warm-up of {warmup} "
                                                          f"bars, {left} left to evaluate "
                                                          f"(at least 2 needed); increase train_bars or remove the longest windows.")
        results = []
        for c in candidates:
            candidate = _candidate_strategy(strategy_cls, base, c)
            m, window = _window_metrics(candidate, data, first, boundary, bars_per_year)
            score = m[key]
            if score is None or not np.isfinite(score):
                raise ValueError(f"Candidate {c} has no finite score on the training.")
            results.append({"parameters": c, "score": score,
                            "metrics": {k: m[k] for k in ("total_return_pct", "sharpe_ratio",
                                                          "max_drawdown_pct", "num_trades", "round_trips")},
                            **sample_fields(int(m["round_trips"]), min_round_trips),
                            **({"eb": eb_raw(_eb_trades(candidate, window))} if select == "eb" else {})})
        pool = [i for i, r in enumerate(results) if not r.get("excluded")]
        if not pool:
            raise NotEnoughTrades(NOT_ENOUGH_TRADES.format(n=min_round_trips))
        eb_info = None
        if select == "eb":
            eb_info = apply_eb(results)
            if eb_info is None:
                raise eb_empty_pool(results, min_round_trips)
            picked = eb_best(results)                                   # the first wins on ties
        else:
            picked = max(pool, key=lambda i: results[i]["score"])       # the first wins on ties
        chosen = results[picked]["parameters"]
        chosen_strategy = _candidate_strategy(strategy_cls, base, chosen)
        test_m, test_w = _window_metrics(chosen_strategy, data, boundary, end, bars_per_year)
        return {
            "training_start": fmt(idx[start]), "training_evaluated_from": fmt(idx[first]),
            "training_end": fmt(idx[boundary - 1]), "test_start": fmt(idx[boundary]), "test_end": fmt(idx[end - 1]),
            "training": results, "chosen": chosen,
            **({"chosen_strategy": chosen_strategy.name} if multi else {}),
            **({"eb": _eb_block(eb_info, results[picked], _eb_trades(chosen_strategy, test_w)[1])} if eb_info else {}),
            "test": {k: test_m[k] for k in ("total_return_pct", "cagr_pct", "sharpe_ratio",
                                            "max_drawdown_pct", "num_trades", "buy_and_hold_return_pct")},
        }, test_w

    folds, oos, oos_asset = [], [], []
    for number, boundary in enumerate(boundaries, 1):
        fold, w = fit_and_test(boundary, boundary + test_bars)
        folds.append({"fold": number, **fold})
        oos.append(w.returns)
        oos_asset.append(w.asset_returns)
    holdout = fit_and_test(limit, n)[0] if holdout_bars else None

    # Buy & Hold over the same test windows, concatenated like the strategy.
    combined = pd.concat(oos)
    equity = base.initial_capital * (1 + combined).cumprod()
    oos_m = compute_metrics(combined, pd.concat(oos_asset), equity, pd.DataFrame(columns=["side", "price"]),
                            base.initial_capital, base.risk_free_rate, bars_per_year=bars_per_year)
    return {
        "mode": "locked" if holdout_bars else "strict",
        "objective": objective,
        "training": training,
        "base_params": asdict(base),
        "folds": folds,
        "oos": {k: oos_m[k] for k in ("bars", "total_return_pct", "cagr_pct", "sharpe_ratio", "max_drawdown_pct",
                                      "buy_and_hold_return_pct")},
        "holdout": holdout,
        **({"select": "eb"} if select == "eb" else {}),
        **({"strategy_counts": _strategy_counts([_candidate_strategy(strategy_cls, base, c).name for c in candidates],
                                                [f["chosen_strategy"] for f in folds]),
            "candidates_count": len(candidates), "selection_note": SELECTION_NOTE} if multi else {}),
    }


# ============================================ Out-of-sample validation
# Normalization ranges of the ratios in Jesse (fitness.py, see jesse_score).
_JESSE_RATIOS = {"sharpe": ("sharpe_ratio", 5.0), "sortino": ("sortino_ratio", 15.0),
                 "calmar": ("calmar_ratio", 30.0)}
_JESSE_FLOOR = 0.0001
_HOLDOUT_KEYS = ("bars", "total_return_pct", "cagr_pct", "sharpe_ratio", "sortino_ratio", "calmar_ratio",
                 "max_drawdown_pct", "round_trips", "num_trades", "buy_and_hold_return_pct")


def jesse_score(metrics: dict, optimal_trades: int = 30, ratio: str = "sharpe") -> float:
    """
    Jesse's optimization score, written from scratch from its definition.

    Source: Jesse (MIT, Copyright (c) 2020 Jesse.Trade), `jesse/modes/optimize_mode/
    fitness.py`, function `get_fitness`, read at commit 54f9922 (30/11/2026), and
    `jesse.helpers.normalize`; https://github.com/jesse-ai/jesse. Code not copied.
    With T = closed trades of the period (`round_trips`):

    * T <= 5 → 0.0001 (unusable combination);
    * ratio <= 0, missing or non-finite (even +inf) → 0.0001. Jesse discards only the
      ratio < 0; here 0 too, because `compute_metrics` rounds Sharpe to
      3 decimals and a Sharpe of −0.0004 would arrive as −0.0 (or 0.0) and get
      0.5 / 5.5 × the trades factor instead of the minimum;
    * otherwise min(log10(T) / log10(optimal_trades), 1) × (ratio + 0.5) / (max + 0.5),
      with max = 5 for Sharpe, 15 for Sortino, 30 for Calmar (like Jesse the
      normalized ratio is not clipped at 1: beyond max the score exceeds 1).

    `optimal_trades` is the number of trades expected in the training period (Jesse
    advises not keeping it low); it must be > 1. Omega, Serenity and Jesse's
    «smart» versions are not there because QTS does not compute those ratios.
    """
    if ratio not in _JESSE_RATIOS:
        raise ValueError(f"ratio must be one of {sorted(_JESSE_RATIOS)}.")
    if optimal_trades <= 1:
        raise ValueError("optimal_trades must be > 1 (log10(1) = 0).")
    trades = int(metrics.get("round_trips") or 0)
    if trades <= 5:
        return _JESSE_FLOOR
    key, top = _JESSE_RATIOS[ratio]
    value = metrics.get(key)
    if value is None or not np.isfinite(value) or value <= 0:
        return _JESSE_FLOOR
    trades_factor = min(np.log10(trades) / np.log10(optimal_trades), 1.0)
    return float(trades_factor * (value + 0.5) / (top + 0.5))


def _degradation(train_sharpe: float | None, test_sharpe: float | None,
                 threshold: float) -> tuple[bool, str | None]:
    """
    Is the out-of-sample result untrustworthy? `(degraded, reason)`, in this order:

    * `training_not_positive`: training Sharpe <= 0 (or missing). The choice was already
      weak: no comparison with the test, which with values near 0 would be unstable
      (−0.001 → −0.002 is worse, −0.002 → −0.001 is not) and would make a negative
      test only slightly less bad than the training pass as «passed»;
    * `test_not_available`: test Sharpe missing or non-finite;
    * `sign_change`: test Sharpe <= 0 with positive training;
    * `below_threshold`: test Sharpe < threshold × training Sharpe.
    """
    if train_sharpe is None or not np.isfinite(train_sharpe) or train_sharpe <= 0:
        return True, "training_not_positive"
    if test_sharpe is None or not np.isfinite(test_sharpe):
        return True, "test_not_available"
    if test_sharpe <= 0:
        return True, "sign_change"
    if test_sharpe < threshold * train_sharpe:
        return True, "below_threshold"
    return False, None


_HOLDOUT_METHODS = ("grid", "genetic")
_GENETIC_FIXED = {"elite": 2, "tournament": 3, "mutation_rate": 0.2}     # passed to genetic_search
NO_GENETIC_COMBINATION = ("No combination: with method=genetic the minimum short < maximum long is required "
                                                    "(short_windows and long_windows).")
NO_GENETIC_VALID = ("No valid combination found by the genetic search: widen the ranges of "
                                        "short_windows and long_windows (short < long is required) or change the seed.")


def holdout_validation(
    strategy_cls: type[BaseStrategy] | None,
    data: pd.DataFrame,
    candidates: Iterable[dict] | None,
    train_frac: float = 0.7,
    objective: str = "jesse",
    base_params: StrategyParams | None = None,
    degrade_threshold: float = 0.5,
    optimal_trades: int = 30,
    jesse_ratio: str = "sharpe",
    bars_per_year: int | None = None,
    *,
    method: str = "grid",
    space: dict | None = None,
    seed: int = 0,
    population: int = 16,
    generations: int = 10,
    shown: int = 20,
    min_round_trips: int = 0,
    select: str = "score",
) -> dict:
    """
    Choice of the parameters on the training, check on the test with frozen parameters
    (like Jesse's optimization: training period and
    testing period).

    The first `round(len(data) · train_frac)` bars are the training, the others the
    test. Every candidate (changes to `base_params`) is evaluated **only** on the
    training with `_window_metrics` (starts without a position and liquidates at the end,
    like the walk-forward windows); the highest score wins
    (`objective`: "jesse" with `jesse_score`, "sharpe" or "total_return"), on ties
    the first in the list. The test does not take part in the choice: the test's indicators
    use the training's history as warm-up, never the other way round.

    All the candidates are evaluated on the same stretch of the training, from
    `split["training_evaluated_from"]`: the bar where the candidate with the longest
    warm-up (`warmup_bars()`) is ready. The indicators use the previous history,
    which does not enter the metrics: long windows do not pay for flat warm-up
    bars. The test does not change.

    Every candidate has `usable`, which depends on the objective: with "jesse" a score
    above the minimum 0.0001 (more than 5 trades and ratio > 0), with "sharpe" training
    Sharpe > 0, with "total_return" training return > 0 with at least one closed
    trade. The result's `usable` is that of the chosen candidate, false only when
    none is usable (`usable_candidates` counts them): the choice exists anyway, but
    must not be used. `chosen_reason`: "best_score" if the best score belongs to a single
    candidate; on ties the first in the list wins, "tie_first_by_order" among usable
    candidates, "first_by_order" when none is (with "jesse", all at the minimum).

    `degraded` says when not to trust the result (see `_degradation`): training
    Sharpe <= 0, test Sharpe missing, test Sharpe <= 0 or below
    `degrade_threshold` × the training one; `degrade_reason` says which.

    A single split is not enough to trust, and rerunning it with other candidates after
    seeing the test is equivalent to choosing on the test: for more periods use
    `walk_forward` with `holdout_bars`. Split dates as in the backtest
    (`metrics.time_formatter`).

    `method="grid"` (default) is the above; the response says `"method": "grid"` and
    `"genetic": None`. With `method="genetic"` the candidates are not
    listed (`candidates` empty or None) and the choice is made by
    `optimization.genetic_search` in the space `space` ({name: (minimum, maximum)}), with
    `population` individuals for `generations` generations and seed `seed` (at most
    population × (generations + 1) evaluations). The search receives only the training
    (`data.iloc[:split]`) and every combination is evaluated like the grid's candidates,
    with `_window_metrics` on the same stretch of the training, after the longest
    warm-up of the valid corners of `space` (`optimization.space_extremes`; no valid
    corner → ValueError). Invalid combinations (e.g. short >= long) or with a non-finite
    score are discarded. `chosen` is the best found; on equal scores the first combination
    evaluated wins (`chosen_reason` as above, with the evaluation order in place of the list's).
    `candidates` has the choice first (`chosen_index` = 0), then the other valid ones from the
    highest score (on ties in evaluation order), at most `shown`; `usable_candidates` and
    `chosen_reason` count all the valid ones. The test does not change: parameters frozen
    on the bars after the split. The `genetic` block reports seed, population,
    generations, elite, tournament, mutation, `space` as [minimum, maximum], `history`
    (best score after each generation, None until a valid combination has been
    found; with elitism it then does not fall), `evaluations` (combinations
    tried), `valid` (the valid ones) and `shown` (rows in `candidates`). If in the whole
    search there is no valid combination: ValueError `NO_GENETIC_VALID`.

    `strategy_cls` can be None (the strategy of `base_params`' parameters). A grid candidate can have the key
    `"strategy"` (see `_candidate_strategy`): the choice is also between strategies, on ties the first
    of the list wins and the test does not take part. Only in that case the response has `chosen_strategy`,
    `strategy_counts` (the chosen strategy counts 1, the others 0) and `selection_note`.

    `min_round_trips` (0 = off, at most 500, keyword only): every row has `sample_warning` (fewer than
    30 closed trades on the training); with a threshold > 0 the rows with fewer closed trades on the training
    have `excluded` (and `excluded_reason`), stay in the list, cannot be chosen and do not count for
    `usable_candidates` or `chosen_reason`; the response reports `min_round_trips`. No row reaching it:
    `NotEnoughTrades` (a `ValueError`). With the genetic search the excluded ones are worth −∞ in the selection
    and in `candidates` come after the others. The threshold counts only the training trades.

    `select` (keyword only): "score" (default) is the usual choice; "eb" chooses, among the non-excluded
    rows with at least 2 closed trades on the training and per-trade deviation > 0, the one with the highest
    corrected average return per trade (`eb_shrink`, Empirical Bayes; on ties the first). With the genetic search
    the search stays the one with the usual score and the correction chooses among all the valid evaluated
    combinations; `candidates` has the choice first, then the others from the highest corrected value. With "eb"
    the choice follows the average return per trade, not Jesse or the Sharpe: `usable`, `degraded` and the rest
    are those of the chosen candidate, `chosen_reason` is "eb_best" or "eb_tie_first_by_order". Every row has
    `eb` (`raw_pct`, `std_error_pct`, `shrunk_pct`, `reduction_pct`, `n`; None with n < 2 or deviation 0) and
    the response `select` and the `eb` block (`m_pct`, `tau2`, `pool`, raw, corrected and reduction of the chosen
    one, `test_avg_trade_pct` = average return per trade in the test, `note`). No row in the group:
    `NotEnoughTrades` or `NoTradeSpread` (`optimization.eb_empty_pool`). Without "eb" none of this.
    """
    if method not in _HOLDOUT_METHODS:
        raise ValueError(f"method must be one of {', '.join(_HOLDOUT_METHODS)}.")
    if objective not in ("jesse", *_OBJECTIVES):
        raise ValueError(f"objective must be one of {sorted(('jesse', *_OBJECTIVES))}")
    if not 0 < train_frac < 1:
        raise ValueError("train_frac must be between 0 and 1, both excluded.")
    if not 0 <= degrade_threshold <= 1:
        raise ValueError("degrade_threshold must be between 0 and 1.")
    if objective == "jesse":
        jesse_score({}, optimal_trades, jesse_ratio)          # validates optimal_trades and ratio
    min_round_trips = check_min_round_trips(min_round_trips)
    check_select(select)
    genetic = method == "genetic"
    candidates = [dict(c) for c in candidates] if candidates is not None else []
    base = base_params or StrategyParams()
    if genetic:
        if space is None:
            raise ValueError("With method=genetic space ({name: (minimum, maximum)}) is required.")
        if candidates:
            raise ValueError("With method=genetic the candidates are not listed: candidates must be empty or None.")
        if not 1 <= shown:
            raise ValueError("shown must be at least 1.")
        unknown = [k for k in space if k not in {f.name for f in fields(base)}]
        if unknown:
            raise ValueError(f"space: unknown parameters {unknown}.")
        from strategy import optimization

        corners = []
        for c in optimization.space_extremes(space, base):
            try:
                replace(base, **c)
            except (ValueError, TypeError):
                continue                                       # invalid corner (e.g. short >= long)
            corners.append(c)
        if not corners:
            raise ValueError(NO_GENETIC_COMBINATION)
    else:
        if not candidates:
            raise ValueError("At least one candidate is required.")
        for c in candidates:                                   # invalid parameters: error right away
            _candidate_strategy(strategy_cls, base, c)
    multi = any("strategy" in c for c in candidates)
    n = len(data)
    split = round(n * train_frac)
    if split < 2 or n - split < 2:
        raise ValueError("Training and test must have at least 2 bars each.")
    warmup, slowest = _longest_warmup(strategy_cls, base, corners if genetic else candidates)
    if split - warmup < 2:
        who = "The corner of the space" if genetic else "The candidate"
        raise ValueError(f"{who} {slowest} cannot be evaluated on the training ({split} bars out of {n}, "
                                                  f"train_frac={train_frac}): warm-up of {warmup} bars.")

    def subset(m: dict) -> dict:
        return {k: m.get(k) for k in _HOLDOUT_KEYS}

    def usable(m: dict, value: float) -> bool:
        if objective == "jesse":
            return value > _JESSE_FLOOR
        if objective == "sharpe":
            return value > 0
        return value > 0 and (m.get("round_trips") or 0) >= 1     # total_return

    def raw_score(m: dict) -> float | None:
        if objective == "jesse":
            return jesse_score(m, optimal_trades, jesse_ratio)
        value = m[_OBJECTIVES[objective]]
        return float(value) if value is not None and np.isfinite(value) else None

    def score(m: dict) -> float:
        value = raw_score(m)
        if value is None:
            raise ValueError("A candidate has no finite score on the training.")
        return value

    def training_metrics(c: dict, strategy: BaseStrategy) -> tuple[dict, WindowResult]:
        try:
            return _window_metrics(strategy, data, warmup, split, bars_per_year)
        except ValueError as exc:
            raise ValueError(f"Candidate {c} cannot be evaluated on the training ({split} bars "
                                                          f"out of {n}, train_frac={train_frac}): {exc}") from exc

    ga_block = None
    if genetic:
        evaluated: list[dict] = []                             # valid rows, in evaluation order

        def evaluate(p: dict) -> dict | None:
            try:
                strategy = _candidate_strategy(strategy_cls, base, p)
            except (ValueError, TypeError):
                return None                                    # invalid combination, as in the corners
            m, window = training_metrics(p, strategy)          # only the bars [warmup, split)
            value = raw_score(m)
            if value is None or not np.isfinite(value):
                return None
            row = {"parameters": dict(p), "score": value, "usable": usable(m, value), "training": subset(m),
                   **sample_fields(int(m["round_trips"]), min_round_trips),
                   **({"eb": eb_raw(_eb_trades(strategy, window))} if select == "eb" else {})}
            evaluated.append(row)
            return row

        try:
            ga = optimization.genetic_search(strategy_cls, data.iloc[:split], space, base, population=population,
                                             generations=generations, seed=seed, evaluate=evaluate,
                                             min_round_trips=min_round_trips, select=select, **_GENETIC_FIXED)
        except optimization.NoValidCombination:
            raise ValueError(NO_GENETIC_VALID) from None
        top = ga["best"]
        eb_info = ga.get("eb")
        rest = (r for r in evaluated if r is not top)
        others = (sorted(rest, key=eb_order_key) if select == "eb" else
                  sorted(rest, key=lambda r: r["score"], reverse=True) if not min_round_trips else
                  sorted(rest, key=lambda r: (r["excluded"], -r["score"])))
        everything = [top] + others                            # `sorted` is stable: on ties, the evaluation order
        rows = everything[:shown]
        best = 0
        chosen = top["parameters"]
        ga_block = {"seed": seed, "population": population, "generations": generations, **_GENETIC_FIXED,
                    "space": {k: [v[0], v[1]] for k, v in space.items()},
                    # −∞ (none valid up to that generation) is not JSON: None.
                    "history": [h if np.isfinite(h) else None for h in ga["history"]],
                    "evaluations": ga["evaluations"], "valid": len(evaluated), "shown": len(rows)}
    else:
        rows = []
        for c in candidates:
            candidate = _candidate_strategy(strategy_cls, base, c)
            m, window = training_metrics(c, candidate)
            value = score(m)
            rows.append({"parameters": c, "score": value, "usable": usable(m, value), "training": subset(m),
                         **sample_fields(int(m["round_trips"]), min_round_trips),
                         **({"eb": eb_raw(_eb_trades(candidate, window))} if select == "eb" else {})})
        everything = rows
        eligible = [i for i, r in enumerate(rows) if not r.get("excluded")]
        if not eligible:
            raise NotEnoughTrades(NOT_ENOUGH_TRADES.format(n=min_round_trips))
        if select == "eb":
            eb_info = apply_eb(rows)
            if eb_info is None:
                raise eb_empty_pool(rows, min_round_trips)
            best = eb_best(rows)                                         # the first wins on ties
        else:
            best = max(eligible, key=lambda i: rows[i]["score"])         # the first wins on ties
        chosen = candidates[best]
    everything = [r for r in everything if not r.get("excluded")]        # only those that can be chosen
    usable_count = sum(r["usable"] for r in everything)
    if select == "eb":
        top = rows[best]["eb"]["shrunk_pct"]
        tied = sum(r["eb"]["shrunk_pct"] == top for r in everything if eb_eligible(r))
        chosen_reason = "eb_best" if tied == 1 else "eb_tie_first_by_order"
    elif sum(r["score"] == rows[best]["score"] for r in everything) == 1:
        chosen_reason = "best_score"
    else:
        chosen_reason = "tie_first_by_order" if rows[best]["usable"] else "first_by_order"
    chosen_strategy = _candidate_strategy(strategy_cls, base, chosen)
    test_m, test_w = _window_metrics(chosen_strategy, data, split, n, bars_per_year)
    train, test = rows[best]["training"], subset(test_m)
    degraded, reason = _degradation(train["sharpe_ratio"], test["sharpe_ratio"], degrade_threshold)
    idx = data.index
    fmt = time_formatter(idx)
    return {
        "method": method,
        "objective": objective,
        **({"optimal_trades": optimal_trades, "jesse_ratio": jesse_ratio} if objective == "jesse" else {}),
        "split": {"train_start": fmt(idx[0]), "training_evaluated_from": fmt(idx[warmup]),
                  "train_end": fmt(idx[split - 1]), "test_start": fmt(idx[split]), "test_end": fmt(idx[-1]),
                  "train_bars": split, "training_evaluated_bars": split - warmup, "test_bars": n - split},
        "base_params": asdict(base),
        "candidates": rows,
        "usable": rows[best]["usable"],
        "usable_candidates": usable_count,
        "chosen_index": best,
        "chosen_reason": chosen_reason,
        "chosen": chosen,
        "training": train,
        "test": test,
        "degraded": degraded,
        "degrade_reason": reason,
        "degrade_threshold": degrade_threshold,
        "genetic": ga_block,
        **({"min_round_trips": min_round_trips} if min_round_trips else {}),
        **({"select": "eb", "eb": _eb_block(eb_info, rows[best], _eb_trades(chosen_strategy, test_w)[1])}
           if select == "eb" else {}),
        **({"chosen_strategy": chosen_strategy.name,
            "strategy_counts": _strategy_counts([_candidate_strategy(strategy_cls, base, c).name for c in candidates],
                                                [chosen_strategy.name]),
            "selection_note": SELECTION_NOTE} if multi else {}),
    }


# =================================================== Signal study
def _fragility(values: np.ndarray) -> float | None:
    """
    Fragility as in `metrics.round_trip_stats`, on returns as fractions: with g =
    median of the gains, tail losses are those with |loss| >= 3·g; fragility =
    (maximum tail loss / g) × (number of tail losses / n). 0 without tail losses,
    None without gains.
    """
    wins = values[values > 0]
    if not len(wins):
        return None
    g = float(np.median(wins))
    tail = np.abs(values[values < 0])
    tail = tail[tail >= 3 * g - 1e-12]       # same margin as round_trip_stats
    return float(tail.max() / g * len(tail) / len(values)) if len(tail) else 0.0


def _pct(value) -> float | None:
    """Fraction → percentage points to 4 decimals; + 0.0 turns −0.0 into 0.0."""
    return round(float(value) * 100, 4) + 0.0 if value is not None else None


def _check_horizons(horizons: Sequence[int]) -> list[int]:
    """Horizons of the signal study: integers >= 1 without repetitions (ValueError otherwise)."""
    hs = list(horizons)
    if not hs or any(isinstance(h, bool) or not isinstance(h, (int, np.integer)) or h < 1 for h in hs):
        raise ValueError("horizons must contain integers >= 1.")
    if len(set(hs)) != len(hs):
        raise ValueError("horizons must not have repetitions.")
    return hs


def _outcome_summary(values: np.ndarray) -> dict:
    """% positive, mean, median and worst of a vector of outcomes (fractions), in percentage points; None if empty."""
    if not len(values):
        return {"positive_pct": None, "mean_pct": None, "median_pct": None, "worst_pct": None}
    return {
        "positive_pct": round(float((values > 0).mean()) * 100, 2),
        "mean_pct": _pct(float(values.mean())),
        "median_pct": _pct(np.median(values)),
        "worst_pct": _pct(values.min()),
    }


def signal_study(strategy: BaseStrategy, data: pd.DataFrame, horizons: Sequence[int] = (1, 5, 20),
                 entry: str = "close") -> dict:
    """
    Value of the entry signal alone: fixed-horizon return after every
    crossing of the signal from 0 to 1, regardless of when the strategy
    would exit (logic from TradeTracer's signal backtest).

    **It measures the quality of the signal, not an obtainable return**: no
    commissions, slippage, exits or overlap between events.

    Events: true crossings of the signal from 0 to 1, i.e. bars t > `strategy.warmup_bars()`
    with signal 1 at t and 0 at t − 1, both valid bars. A signal already at 1 on the
    first valid bar (t = warmup) is not an event: the signal before is not defined and
    there is no observed crossing (the backtest would instead buy on the next bar).
    Outcome at h bars:
    * `entry="close"` (default): close(t + h) / close(t) − 1;
    * `entry="next_open"`: close(t + h) / open(t + 1) − 1, like the backtest's
      order; if the open of t + 1 is missing (NaN, infinite or <= 0) close(t) is used,
      the same fallback as the backtest.
    Events with t + h beyond the last bar stay out of that horizon
    (`excluded_events`; in the single event the outcome is None).

    For every horizon: number of events, % positive, mean, median, worst
    (in percentage points) and `fragility_ratio` (same definition as
    `metrics.round_trip_stats`). `baseline` is the same outcome computed from
    **all** the valid bars (t from `warmup_bars` to the last with t + h in the data,
    events included); `excess_mean_pct` = mean of the events − mean of the baseline.

    The signal is computed once on all the data with `generate_signals`: this is
    legitimate because `assert_no_lookahead` (test_lookahead.py) guarantees that the
    signal at t does not change by truncating the data after t, so the event at t is
    decided only with data up to t (test_signal_study verifies it here too).
    """
    if entry not in ("close", "next_open"):
        raise ValueError("entry must be 'close' or 'next_open'.")
    hs = _check_horizons(horizons)
    if entry == "next_open" and "open" not in data.columns:
        raise ValueError("With entry='next_open' the 'open' column is required.")

    sig = strategy.generate_signals(data)
    n = len(sig)
    warmup = int(strategy.warmup_bars())
    close = sig["close"].to_numpy(dtype=float)
    # Closes that are non-finite or <= 0 would give NaN (invalid JSON) or distorted outcomes: error as in the backtest.
    check_close(close[warmup:], sig.index[warmup:])
    signal = sig["signal"].to_numpy(dtype=float)
    prev = np.concatenate(([0.0], signal[:-1]))
    events = np.flatnonzero((signal == 1) & (prev == 0))
    events = events[events > warmup]                   # only crossings between two valid bars

    if entry == "close":
        base = close
    else:
        nxt = np.full(n, np.nan)
        nxt[:-1] = sig["open"].to_numpy(dtype=float)[1:]
        with np.errstate(invalid="ignore"):
            missing = ~(np.isfinite(nxt) & (nxt > 0))
        base = np.where(missing, close, nxt)           # entry price for a signal at t

    fmt = time_formatter(sig.index)
    per_event = {int(t): {} for t in events}
    rows = []
    for h in hs:
        h = int(h)
        valid = np.arange(warmup, max(warmup, n - h))           # t with t + h in the data
        outcome = close[valid + h] / base[valid] - 1 if len(valid) else np.empty(0)
        ok = events[events + h < n]
        ev = close[ok + h] / base[ok] - 1
        for t in events:
            per_event[int(t)][str(h)] = None
        for t, r in zip(ok, ev):
            per_event[int(t)][str(h)] = _pct(r)
        base_mean = float(outcome.mean()) if len(outcome) else None
        mean = float(ev.mean()) if len(ev) else None
        summary, base_summary = _outcome_summary(ev), _outcome_summary(outcome)
        rows.append({
            "horizon": h,
            "events": len(ev),
            "excluded_events": int(len(events) - len(ev)),
            "positive_pct": summary["positive_pct"],
            "mean_pct": summary["mean_pct"],
            "median_pct": summary["median_pct"],
            "worst_pct": summary["worst_pct"],
            "fragility_ratio": round(f, 4) if len(ev) and (f := _fragility(ev)) is not None else None,
            "baseline": {
                "bars": len(outcome),
                "positive_pct": base_summary["positive_pct"],
                "mean_pct": base_summary["mean_pct"],
                "median_pct": base_summary["median_pct"],
            },
            "excess_mean_pct": _pct(mean - base_mean) if mean is not None and base_mean is not None else None,
        })
    return {
        "entry": entry,
        "warmup_bars": warmup,
        "bars": n,
        "horizons": rows,
        "events": [{"date": fmt(sig.index[t]), "returns_pct": per_event[int(t)]} for t in events],
        "note": "signal quality, not an achievable return: no costs, exits or overlaps",
    }


CONFUSION_RULE = (
    "Forecast at the close of bar t with only the data up to t: signal 1 = “goes up”, signal 0 = “does not go up”. "
        "Reality: the close of t + h exceeds the close of t by more than the round-trip cost (2 × commission in "
        "basis points). The last h bars are left out: they do not have the future yet."
)


def _share(num: int, den: int) -> float | None:
    """Ratio in percentage points to 2 decimals (+ 0.0 removes the −0.0); None with denominator 0."""
    return round(num / den * 100, 2) + 0.0 if den else None


def signal_confusion(strategy: BaseStrategy, data: pd.DataFrame, horizons: Sequence[int] = (1, 5, 20),
                     fee_bps: float = 0.0) -> dict:
    """
    2×2 table of the signal: for every horizon h, the signal of every bar t read as a
    forecast «the price rises» (signal 1) or «does not rise» (signal 0), against what actually happened.

    * forecast: `signal[t] == 1`, computed with data up to t;
    * reality: `close[t + h] / close[t] − 1 > 2 · fee_bps / 10000`, strictly (a return equal to the
      threshold is not a rise): the threshold is the round-trip cost, so a «rise» is a rise that
      would pay the commissions. Base always close → close, whatever the backtest's entry;
    * evaluated bars: t from `warmup_bars()` to `n − h − 1` (the last h excluded, no future).

    Cells: `hits` (1 and rise), `false_alarms` (1 without rise), `misses` (0 with rise), `correct_flat`
    (0 without rise); `precision_pct` = hits / (hits + false_alarms), `recall_pct` = hits / (hits + misses),
    `rise_share_pct` = (hits + misses) / bars, in percentage points to 2 decimals (None with denominator 0).

    Like `signal_study`, the signal is computed once on all the data with `generate_signals`: this is legitimate because
    `assert_no_lookahead` guarantees that the signal at t does not change by truncating the data after t, so the forecast
    at t uses only data up to t (a test verifies it here too).
    """
    hs = _check_horizons(horizons)
    fee = check_bps("fee_bps", fee_bps)
    sig = strategy.generate_signals(data)
    n = len(sig)
    warmup = int(strategy.warmup_bars())
    close = sig["close"].to_numpy(dtype=float)
    check_close(close[warmup:], sig.index[warmup:])
    signal = sig["signal"].to_numpy(dtype=float)
    threshold = 2 * fee / 10_000
    rows = []
    for h in hs:
        h = int(h)
        t = np.arange(warmup, max(warmup, n - h))               # t with t + h in the data
        pred = signal[t] == 1
        # Comparison at 12 decimals: 102/100 − 1 = 0.020000000000000018 must not beat a 2 % threshold (binary noise).
        rise = (np.round(close[t + h] / close[t] - 1, 12) > np.round(threshold, 12) if len(t)
                else np.zeros(0, dtype=bool))
        hits = int((pred & rise).sum())
        false_alarms = int((pred & ~rise).sum())
        misses = int((~pred & rise).sum())
        rows.append({
            "horizon": h, "bars": int(len(t)), "hits": hits, "false_alarms": false_alarms, "misses": misses,
            "correct_flat": int((~pred & ~rise).sum()),
            "precision_pct": _share(hits, hits + false_alarms),
            "recall_pct": _share(hits, hits + misses),
            "rise_share_pct": _share(hits + misses, int(len(t))),
        })
    return {"fee_bps": fee, "threshold_pct": _pct(threshold), "warmup_bars": warmup, "bars": n,
            "horizons": rows, "rule": CONFUSION_RULE}


# ======================================================= Opening gap
GAP_THRESHOLDS_DEFAULT = (2, 4, 6)
GAP_MIN_EVENTS = 30            # below this number of events: «small sample» warning
_GAP_EPS = 1e-12               # tolerance on the thresholds: an exact -4% gap is an event at threshold 4
GAP_NOTE = "figures to verify, not to use; fixed thresholds"


def _gap_thresholds(thresholds) -> list:
    values = list(thresholds)
    if not values:
        raise ValueError("thresholds must contain at least one threshold.")
    for v in values:
        ok = isinstance(v, (int, float, np.integer, np.floating)) and not isinstance(v, (bool, np.bool_))
        if not (ok and np.isfinite(v) and 0 < v < 100):
            raise ValueError("thresholds must contain numbers greater than 0 and less than 100 (in %).")
    if len(set(values)) != len(values):
        raise ValueError("thresholds must not have repetitions.")
    return values


def _gap_costs(fee_bps, slippage_bps) -> tuple[float, float]:
    for v in (fee_bps, slippage_bps):
        if isinstance(v, bool) or not isinstance(v, (int, float, np.integer, np.floating)) \
                or not (np.isfinite(v) and 0 <= v < 10_000):
            raise ValueError("fee_bps and slippage_bps must be finite numbers between 0 (included) and 10000 (excluded).")
    return float(fee_bps) / 1e4, float(slippage_bps) / 1e4


def _gap_outcomes(data: pd.DataFrame, fee_bps: float, slippage_bps: float):
    """
    For every day t >= 1 with a valid open (finite and > 0): (index, gap, outcome). gap = open(t) / close(t − 1) − 1;
    outcome = close(t)(1 − s) / (open(t)(1 + s)) · (1 − c)² − 1 (entry at the open, exit at the close of the
    same day, the backtest's form with costs c and slippage s). An invalid close is an error.
    """
    fee, slip = _gap_costs(fee_bps, slippage_bps)
    if "open" not in data.columns or "close" not in data.columns:
        raise ValueError("The 'open' and 'close' columns are required.")
    open_ = data["open"].to_numpy(dtype=float)
    close = data["close"].to_numpy(dtype=float)
    check_close(close, data.index)
    if len(close) < 2:
        return data.index[:0], np.empty(0), np.empty(0)
    o, c, prev = open_[1:], close[1:], close[:-1]
    with np.errstate(invalid="ignore"):
        valid = np.isfinite(o) & (o > 0)
    o, c, prev = o[valid], c[valid], prev[valid]
    gap = o / prev - 1
    outcome = c * (1 - slip) / (o * (1 + slip)) * (1 - fee) ** 2 - 1
    return data.index[1:][valid], gap, outcome


def _gap_summary(gap: np.ndarray, outcome: np.ndarray, thresholds: list) -> tuple[dict, list]:
    """Baseline (all valid days) and rows by threshold and direction (first «down», then «up»)."""
    base = _outcome_summary(outcome)
    base_mean = float(outcome.mean()) if len(outcome) else None
    rows = []
    for t in thresholds:
        for direction in ("down", "up"):
            with np.errstate(invalid="ignore"):
                mask = gap <= -t / 100 + _GAP_EPS if direction == "down" else gap >= t / 100 - _GAP_EPS
            ev = outcome[mask]
            n = len(ev)
            mean = float(ev.mean()) if n else None
            ci = None
            if n >= 2:
                half = 1.96 * float(ev.std(ddof=1)) / float(np.sqrt(n))
                ci = [_pct(mean - half), _pct(mean + half)]
            rows.append({
                "threshold": t, "direction": direction, "events": n, **_outcome_summary(ev),
                "mean_ci95_pct": ci,
                "excess_mean_pct": _pct(mean - base_mean) if mean is not None and base_mean is not None else None,
                "sample_warning": n < GAP_MIN_EVENTS,
            })
    baseline = {"days": len(outcome), "positive_pct": base["positive_pct"], "mean_pct": base["mean_pct"],
                "median_pct": base["median_pct"]}
    return baseline, rows


def gap_study(data: pd.DataFrame, thresholds: Sequence[float] = GAP_THRESHOLDS_DEFAULT, *, fee_bps: float,
              slippage_bps: float) -> dict:
    """
    Opening-gap study on **daily** candles: after an opening with a strong drop or rise
    relative to the previous close, does the price recover or lose until the close of the same day?

    gap(t) = open(t) / close(t − 1) − 1, for t >= 1 with a valid open (finite and > 0; the other days are skipped;
    an invalid close is an error). Down event at threshold s (in %): gap <= −s %; up: gap >= +s %
    (tolerance 1e-12). Outcome: entry at the open (already known when entering) and exit at the close of the same
    day, with the commissions and slippage of one entry and one exit: close(1 − s) / (open(1 + s)) · (1 − c)² − 1.
    No look-ahead: the outcome of day t uses only open(t), close(t) and close(t − 1) (a test proves it by
    truncation). The costs are mandatory and by name.

    For each threshold and direction (first «down», then «up»): events, % positive, mean, median, worst, 95%
    confidence interval of the mean (normal: mean ± 1.96·sd/√n, None with fewer than 2 events), `excess_mean_pct` =
    mean of the events − mean of the baseline (same outcome on all valid days, events included) and
    `sample_warning` (fewer than 30 events). The thresholds are fixed (numbers > 0 and < 100, without repetitions): no
    choice on the results; if one day it is chosen, only with `walk_forward`.

    It returns `events`: the days with a gap beyond the lowest threshold, in date order (date, gap and outcome).
    """
    thr = _gap_thresholds(thresholds)
    index, gap, outcome = _gap_outcomes(data, fee_bps, slippage_bps)
    baseline, rows = _gap_summary(gap, outcome, thr)
    low = min(thr)
    with np.errstate(invalid="ignore"):
        picked = np.flatnonzero((gap <= -low / 100 + _GAP_EPS) | (gap >= low / 100 - _GAP_EPS))
    fmt = time_formatter(data.index)
    return {
        "thresholds": thr,
        "fee_bps": fee_bps,
        "slippage_bps": slippage_bps,
        "days": len(outcome),
        "start": fmt(index[0]) if len(index) else None,
        "end": fmt(index[-1]) if len(index) else None,
        "baseline": baseline,
        "rows": rows,
        "events": [{"date": fmt(index[i]), "gap_pct": _pct(gap[i]), "outcome_pct": _pct(outcome[i])}
                   for i in picked],
        "note": GAP_NOTE,
    }


def gap_pool(frames: Iterable[pd.DataFrame], thresholds: Sequence[float] = GAP_THRESHOLDS_DEFAULT, *,
             fee_bps: float, slippage_bps: float) -> dict:
    """
    The same numbers as `gap_study` with the events and the baseline of all the symbols put together (every gap and
    every day counts as one, whatever the symbol). Without `events`, `start` and `end`.
    """
    thr = _gap_thresholds(thresholds)
    parts = [_gap_outcomes(frame, fee_bps, slippage_bps) for frame in frames]
    gap = np.concatenate([p[1] for p in parts]) if parts else np.empty(0)
    outcome = np.concatenate([p[2] for p in parts]) if parts else np.empty(0)
    baseline, rows = _gap_summary(gap, outcome, thr)
    return {"thresholds": thr, "fee_bps": fee_bps, "slippage_bps": slippage_bps, "days": len(outcome),
            "baseline": baseline, "rows": rows, "note": GAP_NOTE}


# ======================================================= Monte Carlo
_MC_PERCENTILES = (5, 25, 50, 75, 95)
# Values per block of scenarios: with 250k values (2 MB per matrix) the peak stays around 12 MB,
# bearable even by Pyodide on a phone.
_MC_CHUNK_VALUES = 250_000
_MC_MAX_SIMULATIONS = 10_000
_MC_MAX_VALUES = 20_000_000    # n · trades: beyond that, too many seconds of computation in the browser
_MC_MAX_BAND_VALUES = 2_000_000   # n · (trades + 1) for the bands: beyond that, bands = None with a note
_MC_MAX_BAND_POINTS = 200         # points of the bands at most (subsampled steps)


def _closed_net_pct(round_trips) -> np.ndarray:
    """`net_pct` of the closed trades from a `round_trips` table (DataFrame or list of dictionaries)."""
    table = round_trips if isinstance(round_trips, pd.DataFrame) else pd.DataFrame(list(round_trips))
    if len(table) == 0:
        return np.empty(0)
    if "net_pct" not in table.columns:
        raise ValueError("The trades table must have the 'net_pct' column (see BacktestResult.round_trips).")
    if "status" in table.columns:
        table = table[table["status"].astype(object) == "closed"]
    values = table["net_pct"].to_numpy(dtype=float)
    if not np.isfinite(values).all():
        raise ValueError("Every closed trade must have a finite net_pct.")
    return values


def _paths(factors: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Final return, max drawdown (fractions) and equity after every trade of every row of factors (from 1)."""
    equity = np.cumprod(factors, axis=1)
    peaks = np.maximum(np.maximum.accumulate(equity, axis=1), 1.0)   # the initial capital is the first maximum
    drawdown = np.minimum((equity / peaks).min(axis=1) - 1.0, 0.0)
    return equity[:, -1] - 1.0, drawdown, equity


def _band_steps(k: int) -> np.ndarray:
    """
    Steps of the bands (0 = initial capital, j = after the j-th closed trade): all up to
    `_MC_MAX_BAND_POINTS`, otherwise `_MC_MAX_BAND_POINTS` steps with the first and the last, chosen
    with integers only (i · K // (points − 1)): same steps on every numpy version, no duplicates
    because K / (points − 1) > 1.
    """
    if k + 1 <= _MC_MAX_BAND_POINTS:
        return np.arange(k + 1)
    return np.arange(_MC_MAX_BAND_POINTS) * k // (_MC_MAX_BAND_POINTS - 1)


def _round_list(values: np.ndarray) -> list[float]:
    return [round(float(v), 4) + 0.0 for v in values]           # no −0.0, only Python floats


def _pct_summary(values: np.ndarray) -> dict:
    q = np.percentile(values * 100, _MC_PERCENTILES)
    return {f"p{p}": round(float(v), 4) + 0.0 for p, v in zip(_MC_PERCENTILES, q)}   # no −0.0


def monte_carlo(round_trips, n: int = 1000, seed: int = 12345, method: str = "shuffle",
                exposure: float = 1.0, bands: bool = False) -> dict:
    """
    Monte Carlo on the closed trades: how much final return and drawdown depend
    on the order (or the choice) of the trades.

    `round_trips` is the backtest's trade table (`BacktestResult.round_trips`,
    or the JSON's `round_trips` list): only the rows with `status ==
    "closed"` count; the trade still open stays out, so the «real» return
    here is the one at the last exit, not `total_return_pct` if at the end of the period there is
    an open position. `net_pct` is the net return (commissions and
    slippage included) on the capital **invested** in the trade and does not depend on
    `position_size_pct`; for this reason `exposure` (= `position_size_pct / 100`,
    in (0, 1]) must be passed: every trade multiplies the equity by
    `1 + exposure · net_pct / 100`, as in `round_trip_rows` (outside the trades
    the equity does not move).

    `method`:
    * `"shuffle"`: n random permutations of the same trades. The product of the
      factors does not depend on the order, so the final return is the same in
      all the scenarios (percentiles all equal to the real one): only the drawdown varies.
    * `"bootstrap"`: n samples with replacement, same number of trades:
      both the final return and the drawdown vary.

    The drawdown is computed on the equity **after every closed trade** (starting
    point included), both in the scenarios and in the real one (`actual`): it does not see the
    minimums inside the trades, so it **underestimates** the per-bar drawdown and must not be
    compared with the backtest's `max_drawdown_pct`, only with `actual`.

    Results in percentage points, percentiles 5/25/50/75/95 (with the drawdown,
    negative, p5 is the worst scenario). Same seed, same trades → same
    result: the generator is `np.random.RandomState`, as in
    `metrics.trade_confidence`, because its sequence is fixed across numpy
    versions (server and browser give the same numbers). Permutations and indices
    come from uniform numbers (`random_sample`) read in blocks of scenarios
    (`_MC_CHUNK_VALUES`, 250,000 values: peak of about 12 MB even on a phone),
    so memory stays bounded and the result does not depend on the blocks.

    With `bands=True` the result also has `bands` (for the fan chart):
    `{"step": [0, …, K], "p5", "p25", "p50", "p75", "p95", "actual"}`, parallel lists in
    percentage points of return from the capital. Step j is the equity after the j-th closed
    trade (0 = initial capital, all at 0), K = closed trades; `actual` is the real path,
    the percentiles are computed over all the scenarios at every step. With more than 200 steps
    200 are kept (`_band_steps`, first and last included, chosen deterministically). If
    n · (K + 1) > 2,000,000 the bands are not computed: `bands` is None and `bands_note` says why
    (None when they are there). The bands do not touch the random numbers: the other fields stay
    identical to `bands=False`, which adds neither `bands` nor `bands_note`.

    To put the steps on a time axis: `actual[j]` coincides with the backtest's equity
    (`equity_curve`, in % from the capital) after the exit of the j-th closed trade, but the bar
    depends on the execution. With `execution="next_open"` (default) the exit is paid on the
    bar of `exit_time`: step j ↔ `exit_time` of trade j. With `execution="close"` the order is
    executed at the close of the signal bar (`exit_time`), but the backtest's equity records it on the
    **next** bar (the close → close return of that bar): step j ↔ the bar
    after `exit_time` (test_band_actual_matches_backtest_equity_after_each_exit).

    Limits: `n` integer between 1 and 10,000, n · trades <= 20 million, `seed` integer in
    [0, 2**32) (RandomState's limit); booleans rejected for `n`, `seed` and `exposure`,
    `bands` boolean only.
    """
    if isinstance(n, bool) or not isinstance(n, (int, np.integer)) or not 1 <= n <= _MC_MAX_SIMULATIONS:
        raise ValueError(f"n must be an integer between 1 and {_MC_MAX_SIMULATIONS}.")
    if isinstance(seed, bool) or not isinstance(seed, (int, np.integer)) or not 0 <= seed < 2**32:
        raise ValueError("seed must be an integer in [0, 2**32) (limit of np.random.RandomState).")
    if method not in ("shuffle", "bootstrap"):
        raise ValueError("method must be 'shuffle' or 'bootstrap'.")
    if (isinstance(exposure, bool) or not isinstance(exposure, (int, float, np.integer, np.floating))
            or not 0 < float(exposure) <= 1):
        raise ValueError("exposure must be a number in (0, 1] (position_size_pct / 100).")
    if not isinstance(bands, (bool, np.bool_)):
        raise ValueError("bands must be True or False.")
    exposure = float(exposure)
    net = _closed_net_pct(round_trips)
    k = len(net)
    if n * k > _MC_MAX_VALUES:
        raise ValueError(f"Too many values to simulate: n · trades = {n} · {k} > {_MC_MAX_VALUES:,}; reduce n.")
    out = {"method": method, "simulations": int(n), "seed": int(seed), "exposure": exposure,
           "trades": k, "level": "closed_trades", "sample_warning": k < 30}
    band_note = None
    if bands and k == 0:
        band_note = "no closed trade: no bands"
    elif bands and n * (k + 1) > _MC_MAX_BAND_VALUES:
        band_note = (f"bands not computed: n · (trades + 1) = {n} · {k + 1} > 2,000,000; "
                                          f"reduce n to get them")
    want_bands = bool(bands) and band_note is None
    extra = {"bands": None, "bands_note": band_note} if bands else {}
    if k == 0:
        return {**out, "actual": None, "final_return_pct": None, "max_drawdown_pct": None,
                "note": "no closed trade: nothing to simulate", **extra}

    factors = 1.0 + exposure * net / 100.0
    real_final, real_dd, real_eq = _paths(factors[None, :])
    steps = _band_steps(k)
    cols = steps[1:] - 1                   # column of the equity after trade j (step 0 is the capital)
    rng = np.random.RandomState(seed)
    finals, drawdowns, band_parts = [], [], []
    rows = max(1, _MC_CHUNK_VALUES // k)
    for first in range(0, n, rows):
        u = rng.random_sample((min(rows, n - first), k))
        idx = np.argsort(u, axis=1, kind="stable") if method == "shuffle" else np.minimum((u * k).astype(int), k - 1)
        f, d, eq = _paths(factors[idx])
        finals.append(f)
        drawdowns.append(d)
        if want_bands:
            band_parts.append(eq[:, cols])          # only the steps kept: at most n · 200 values
    if want_bands:
        q = np.percentile((np.concatenate(band_parts) - 1.0) * 100, _MC_PERCENTILES, axis=0)
        extra["bands"] = {
            "step": [int(s) for s in steps],
            **{f"p{p}": [0.0] + _round_list(row) for p, row in zip(_MC_PERCENTILES, q)},
            "actual": [0.0] + _round_list((real_eq[0, cols] - 1.0) * 100),
        }
    return {
        **out,
        "actual": {"final_return_pct": _pct(real_final[0]), "max_drawdown_pct": _pct(real_dd[0])},
        "final_return_pct": _pct_summary(np.concatenate(finals)),
        "max_drawdown_pct": _pct_summary(np.concatenate(drawdowns)),
        "note": "drawdown on the equity at trade end: it underestimates the per-bar one, do not compare it "
                                "with the backtest's max_drawdown_pct",
        **extra,
    }
