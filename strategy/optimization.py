# free signals: https://194-242-56-10.sslip.io/m/gh
"""
strategy/optimization.py
========================
Search for a strategy's parameters: full grid or genetic algorithm.

Warning: both functions evaluate the parameters on **all** the data they
receive, so the result is "in-sample". To estimate how they would do on
new data use them inside `strategy.research.walk_forward` (choice on the training,
out-of-sample check).

The genetic mode takes the idea of the THESIS-fuzzylogic-stocks thesis
(alessandroiva), which optimizes the Gaussians with PyGAD and an objective
0.7 × gain + 0.3 × Sharpe (`objective="thesis"`). Here it is written from scratch
with numpy: tournament, uniform crossover, Gaussian mutation within the limits,
elitism, fixed seed for repeatable results.
"""

from __future__ import annotations

import itertools
from dataclasses import fields, replace
from typing import Any, Callable, Mapping, Sequence

import numpy as np
import pandas as pd

from strategy.metrics import MIN_TRADES_FOR_STATS, round_trip_rows, time_formatter
from strategy.quant_model import (
    EXIT_LIMITS,
    BaseStrategy,
    _reference_price,
    _returns_core,
    check_close,
    check_execution,
    exit_levels,
    start_position,
)

_KEPT = ("total_return_pct", "cagr_pct", "sharpe_ratio", "max_drawdown_pct", "num_trades", "round_trips")
MIN_ROUND_TRIPS_MAX = 500
NOT_ENOUGH_TRADES = "No combination has at least {n} closed trades in the training"
NO_TRADE_SPREAD = ("select=eb cannot correct any combination: in those with at least {n} closed trades in the training "
                   "all the trades have the same return (standard error about 0)")


class NoValidCombination(ValueError):
    """`genetic_search` found no valid combination (all −∞) in the whole search."""


class NotEnoughTrades(ValueError):
    """No combination reaches `min_round_trips` closed trades on the training set."""


class NoTradeSpread(ValueError):
    """Combinations with enough closed trades exist, but their trades all have the same return."""


SELECTS = ("score", "eb")
EB_SE_REL_TOL = 1e-9       # standard error below 1e-9·max(1, |mean|): float noise, treated as 0
EB_MIN_TRADES = 2          # at least 2 closed trades are needed for a per-trade standard deviation


def check_select(value) -> str:
    """`select`: "score" (the score, as always) or "eb" (Empirical Bayes)."""
    if value not in SELECTS:
        raise ValueError(f"select must be one of {', '.join(SELECTS)}, received {value!r}")
    return value


def eb_shrink(estimates, std_errors) -> dict:
    """
    Empirical Bayes winner's correction: every estimate is pulled towards the mean of all of them,
    the more the noisier it is. With x_i the estimates and s_i their standard errors:

        m   = Σ x_i / s_i² / Σ 1 / s_i²                (mean weighted by 1/s²; with all s_i = 0, the plain mean)
        τ²  = max(0, var(x) − mean(s²))                (variance with ddof=0: the «true» part of the spread)
        x̂_i = m + τ² / (τ² + s_i²) · (x_i − m)

    With τ² = 0 all the estimates are worth m (also with s_i = 0: 0/0 reads as «no information on the
    spread»). Returns `{"m", "tau2", "shrunk"}` with `shrunk` a numpy array. Invalid input (different
    lengths, empty, non-finite values or more than one dimension, s_i < 0, non-finite result): ValueError. Only
    numpy, same numbers on the server and in the browser. Nearby candidates are correlated, so the correction is
    an indication, it is not exact.
    """
    x = np.asarray(estimates, dtype=float)
    s = np.asarray(std_errors, dtype=float)
    if x.ndim != 1 or s.ndim != 1 or len(x) != len(s) or len(x) == 0:
        raise ValueError("estimates and std_errors must be two non-empty lists of the same length.")
    if not (np.all(np.isfinite(x)) and np.all(np.isfinite(s))) or np.any(s < 0):
        raise ValueError("estimates and std_errors must be finite and std_errors >= 0.")
    positive = s > 0
    with np.errstate(all="ignore"):                  # overflow with tiny standard errors: the ValueError below says it
        if positive.any():
            w = 1.0 / s[positive] ** 2
            m = float(np.sum(w * x[positive]) / np.sum(w))
        else:
            m = float(np.mean(x))
        tau2 = max(0.0, float(np.var(x)) - float(np.mean(s ** 2)))
    denom = tau2 + s ** 2
    with np.errstate(divide="ignore", invalid="ignore"):
        factor = np.where(denom > 0, tau2 / np.where(denom > 0, denom, 1.0), 0.0)
    shrunk = m + factor * (x - m)
    if not (np.isfinite(m) and np.isfinite(tau2) and np.all(np.isfinite(shrunk))):
        raise ValueError("The correction is not finite: standard errors too small or values too large.")
    return {"m": m, "tau2": tau2, "shrunk": shrunk}


def _pnl_stats(pnl) -> tuple[int, float | None, float | None]:
    """(n, mean, standard error of the mean) of the net returns per trade, in percentage points."""
    values = np.asarray(list(pnl), dtype=float)
    n = len(values)
    if n == 0:
        return 0, None, None
    mean = float(values.mean())
    if n < EB_MIN_TRADES:
        return n, mean, None
    return n, mean, float(values.std(ddof=1)) / float(np.sqrt(n))     # per-trade deviation with ddof=1


def _trade_stats(trades: pd.DataFrame, index, fee_bps: float) -> tuple[int, float | None, float | None]:
    """`_pnl_stats` of the closed trades of `round_trip_rows` (BUY → SELL, `net_pct` net of fees)."""
    rows = round_trip_rows(trades, index, fee_bps)
    return _pnl_stats(r["net_pct"] for r in rows if r["status"] == "closed")


def eb_raw(stats: tuple[int, float | None, float | None]) -> dict | None:
    """A row's `eb` block before the correction; None with fewer than 2 closed trades or deviation 0 (or only float noise)."""
    n, mean, se = stats
    if n < EB_MIN_TRADES or se is None or se <= EB_SE_REL_TOL * max(1.0, abs(mean)):
        return None
    return {"raw_pct": mean, "std_error_pct": se, "shrunk_pct": None, "reduction_pct": None, "n": n}


def eb_eligible(row: dict) -> bool:
    """A row that can enter the correction's group and be chosen: not excluded and with the `eb` block."""
    return row.get("eb") is not None and not row.get("excluded", False)


def apply_eb(rows: Sequence[dict]) -> dict | None:
    """
    Corrects in place the `eb_eligible` rows (`shrunk_pct` and `reduction_pct` = raw − corrected, in percentage
    points) and returns `{"m_pct", "tau2", "pool"}`; None if no row is in the group. The other rows stay as they
    are: their `eb` has `shrunk_pct` None.
    """
    pool = [r for r in rows if eb_eligible(r)]
    if not pool:
        return None
    out = eb_shrink([r["eb"]["raw_pct"] for r in pool], [r["eb"]["std_error_pct"] for r in pool])
    for r, value in zip(pool, out["shrunk"]):
        r["eb"]["shrunk_pct"] = float(value)
        r["eb"]["reduction_pct"] = r["eb"]["raw_pct"] - float(value)
    return {"m_pct": out["m"], "tau2": out["tau2"], "pool": len(pool)}


def eb_order_key(row: dict) -> tuple:
    """Order of `select="eb"`: first the group, by decreasing corrected value; then the others (sorted is stable)."""
    ok = eb_eligible(row) and row["eb"]["shrunk_pct"] is not None
    return (not ok, -row["eb"]["shrunk_pct"] if ok else 0.0)


def eb_best(rows: Sequence[dict]) -> int:
    """Index of the row of the group with the highest corrected value (the first on ties)."""
    return max((i for i, r in enumerate(rows) if eb_eligible(r)), key=lambda i: rows[i]["eb"]["shrunk_pct"])


def eb_empty_pool(rows: Sequence[dict], min_round_trips: int) -> ValueError:
    """
    The error to raise when no row can enter the Empirical Bayes group, with the real cause: `NoTradeSpread` if at
    least one non-excluded row has enough closed trades (so only its standard error, about 0, keeps it out),
    otherwise `NotEnoughTrades`.
    """
    n = max(min_round_trips, EB_MIN_TRADES)

    def closed(row: dict) -> int:
        metrics = row.get("metrics") or row.get("training") or {}      # grid/walk-forward rows, holdout rows
        return int(metrics.get("round_trips") or 0)

    if any(not r.get("excluded") and closed(r) >= n for r in rows):
        return NoTradeSpread(NO_TRADE_SPREAD.format(n=n))
    return NotEnoughTrades(NOT_ENOUGH_TRADES.format(n=n))


def _score(metrics: dict, objective: str) -> float:
    if objective == "sharpe":
        return float(metrics["sharpe_ratio"])
    if objective == "total_return":
        return float(metrics["total_return_pct"])
    if objective == "thesis":
        return 0.7 * metrics["total_return_pct"] / 100 + 0.3 * float(metrics["sharpe_ratio"])
    raise ValueError("objective must be 'sharpe', 'total_return' or 'thesis'.")


def _require_open(data: pd.DataFrame, executions) -> None:
    """
    Without an `open` column `next_open` execution is not possible: error
    right away, instead of silently discarding every combination (the backtest
    raises `ValueError`, which `_evaluate` reads as «invalid combination»).
    """
    if "open" not in data.columns and any(e == "next_open" for e in executions):
        raise ValueError("With execution='next_open' the 'open' column is required; without open use execution='close'.")


def _require_high_low(data: pd.DataFrame, stops_active: bool) -> None:
    """
    Stop loss, take profit or trailing stop active in some candidate on data without `high` or `low`:
    error right away. The backtest would raise `ValueError` for those candidates and `_evaluate` would
    silently discard them (with all of them active, an empty list).
    """
    if stops_active:
        missing = [c for c in ("high", "low") if c not in data.columns]
        if missing:
            raise ValueError(f"Stop loss, take profit, trailing stop and channel trailing require the columns "
                                                          f"'high' and 'low' (missing {missing}).")


def _common_start(strategy_cls, base, data: pd.DataFrame, candidates, start) -> pd.Timestamp:
    """
    First evaluated bar, the same for all the candidates: the latest of
    `start` and the longest warm-up of the valid candidates (those whose
    warm-up fits in the data). This way the scores are compared over the same
    period; without it, a 200-long SMA would be evaluated 150 bars after a 50-long one.
    """
    n = len(data)
    longest = 0
    for overrides in candidates:
        try:
            warmup = int(strategy_cls(replace(base, **overrides)).warmup_bars())
        except (ValueError, TypeError):
            continue                                 # invalid combination
        if warmup < n:
            longest = max(longest, warmup)
    first = start_position(data.index, start)
    if first >= n:
        raise ValueError(f"No bar to evaluate: {n} bars, requested start {start!r}.")
    return data.index[max(longest, first)]


def sample_fields(round_trips: int, min_round_trips: int = 0) -> dict:
    """
    Row keys: `sample_warning` always (fewer than `MIN_TRADES_FOR_STATS` closed trades, a fixed
    threshold of 30 whatever `min_round_trips` is); with `min_round_trips > 0` also `excluded` and, if excluded,
    `excluded_reason`.
    """
    out: dict = {"sample_warning": round_trips < MIN_TRADES_FOR_STATS}
    if min_round_trips > 0:
        out["excluded"] = round_trips < min_round_trips
        if out["excluded"]:
            out["excluded_reason"] = f"excluded: {round_trips} closed trades"
    return out


def check_min_round_trips(value) -> int:
    """`min_round_trips`: an integer between 0 and `MIN_ROUND_TRIPS_MAX` (booleans do not count)."""
    if isinstance(value, bool) or not isinstance(value, (int, np.integer)) or not 0 <= value <= MIN_ROUND_TRIPS_MAX:
        raise ValueError(f"min_round_trips must be an integer between 0 and {MIN_ROUND_TRIPS_MAX}, received {value!r}")
    return int(value)


def _evaluate(strategy_cls, base, data, overrides, objective, bars_per_year, start=None,
              min_round_trips=0, select="score") -> dict | None:
    try:
        params = replace(base, **overrides)
    except ValueError:
        return None                                  # invalid combination
    try:
        result = strategy_cls(params).backtest(data, bars_per_year=bars_per_year, start=start)
    except ValueError:
        return None                                  # e.g. insufficient data for the windows
    m = result.metrics
    score = _score(m, objective)
    if not np.isfinite(score):
        return None
    row = {"parameters": dict(overrides), "score": round(score, 6), "metrics": {k: m[k] for k in _KEPT},
           **sample_fields(int(m["round_trips"]), min_round_trips)}
    if select == "eb":                               # closed trades of the backtest (net_pct, in percentage points)
        table = result.round_trips
        closed = table.loc[table["status"] == "closed", "net_pct"] if table is not None else []
        row["eb"] = eb_raw(_pnl_stats(closed))
    return row


def grid_search(
    strategy_cls: type[BaseStrategy],
    data: pd.DataFrame,
    grid: Mapping[str, Sequence[Any]],
    base_params,
    objective: str = "sharpe",
    bars_per_year: int | None = None,
    start: str | pd.Timestamp | None = None,
    *,
    min_round_trips: int = 0,
    select: str = "score",
) -> list[dict]:
    """
    Tries all the valid combinations of `grid`; returns the results from the best.

    `select`: "score" (default) orders by score; "eb" orders by the average return per trade
    corrected with Empirical Bayes (`eb_shrink`, on the closed trades of each combination), the best corrected
    at the top. Every row has `eb` (`raw_pct`, `std_error_pct`, `shrunk_pct`, `reduction_pct`, `n`; None with
    fewer than 2 closed trades or deviation 0: these rows and the excluded ones cannot be chosen and go to the
    bottom). With "eb" the choice follows the average return per trade, not the Sharpe: the score stays in every
    row. No row in the group: `NotEnoughTrades` (fewer than max(min_round_trips, 2) closed trades) or
    `NoTradeSpread` (enough trades, standard errors about 0).

    `min_round_trips` (default 0 = off, at most 500): the combinations with fewer closed
    trades have `excluded` and `excluded_reason` («excluded: N closed trades») and go to the bottom of the list,
    without changing their score; the best is among the others. If all are excluded: `NotEnoughTrades`.
    Off, order and rows are the usual ones. Every row has `round_trips` in the metrics and
    `sample_warning` (fewer than 30 closed trades).

    All the combinations are evaluated over the same period: the common start is
    the latest of `start` (a date, optional) and the end of the longest
    warm-up in the grid (`_common_start`). That is why the
    result of a combination in the grid may differ from its backtest
    alone, which starts from its own warm-up: to reproduce it pass
    `backtest` the same `start`. A very long window in the grid shortens
    everyone's evaluated period.
    """
    _score({"sharpe_ratio": 0.0, "total_return_pct": 0.0}, objective)   # validates the objective
    min_round_trips = check_min_round_trips(min_round_trips)
    check_select(select)
    _require_open(data, grid.get("execution", [getattr(base_params, "execution", "next_open")]))
    # Effective values per key: the grid's if present, otherwise the base's
    # (a `[None]` grid turns off the base's stop).
    _require_high_low(data, any(v is not None for k in (*EXIT_LIMITS, "trailing_channel_bars")
                                for v in (grid[k] if k in grid else [getattr(base_params, k, None)])))
    names = list(grid)
    combos = [dict(zip(names, values)) for values in itertools.product(*(grid[n] for n in names))]
    common = _common_start(strategy_cls, base_params, data, combos, start)
    out = []
    for overrides in combos:
        r = _evaluate(strategy_cls, base_params, data, overrides, objective, bars_per_year, common,
                      min_round_trips, select)
        if r is not None:
            out.append(r)
    if min_round_trips and out and all(r["excluded"] for r in out):
        raise NotEnoughTrades(NOT_ENOUGH_TRADES.format(n=min_round_trips))
    if select == "eb":
        if apply_eb(out) is None and out:
            raise eb_empty_pool(out, min_round_trips)
        return sorted(out, key=eb_order_key)                            # stable: on a tie, the grid's order
    if min_round_trips == 0:
        return sorted(out, key=lambda r: r["score"], reverse=True)
    return sorted(out, key=lambda r: (r["excluded"], -r["score"]))      # stable: on a tie, the grid's order


def _space_decoder(space: Mapping[str, tuple[float, float]], base_params):
    """
    Names, minimums, maximums and decoding of the genes of `space`: a parameter is an integer if the field of
    `base_params` is an integer (rounded), otherwise a decimal to 6 digits; genes are clipped to the limits.
    """
    names = list(space)
    for n in names:
        if isinstance(getattr(base_params, n), str):
            raise ValueError(f"{n} is a choice, not a number: fix it in base_params or use grid_search.")
    types = {f.name: f.type for f in fields(base_params)}
    # `int | None` (trailing_channel_bars, off in the base) is an integer like `int`: without it, the genetic search would give 12.0.
    is_int = np.array([isinstance(getattr(base_params, n), int) or types.get(n) in (int, "int", "int | None")
                       for n in names])
    lo = np.array([float(space[n][0]) for n in names])
    hi = np.array([float(space[n][1]) for n in names])
    if np.any(lo > hi):
        raise ValueError("Every interval must have minimum <= maximum.")

    def decode(genes: np.ndarray) -> dict:
        vals = np.clip(genes, lo, hi)
        return {n: int(round(v)) if i else float(round(v, 6)) for n, v, i in zip(names, vals, is_int)}

    return names, lo, hi, decode


def _extremes(names, lo, hi, decode) -> list[dict]:
    """Extremes of the space: all the corners if the parameters are few, otherwise one parameter at a time."""
    if len(names) <= 10:
        return [decode(np.array(corner)) for corner in itertools.product(*zip(lo, hi))]
    return [{n: decode(np.where(np.arange(len(names)) == i, bound, lo))[n]}
            for i, n in enumerate(names) for bound in (lo, hi)]


def space_extremes(space: Mapping[str, tuple[float, float]], base_params) -> list[dict]:
    """
    Extremes of `space` decoded as in the genetic search: with at most 10 parameters all the corners
    (in the order of `itertools.product`, from the minimum to the maximum of each parameter), beyond that one
    parameter at a time at the minimum and the maximum. `genetic_search` uses them for the longest
    warm-up of the space; a corner may be an invalid combination (e.g. short >= long).
    """
    return _extremes(*_space_decoder(space, base_params))


def genetic_search(
    strategy_cls: type[BaseStrategy],
    data: pd.DataFrame,
    space: Mapping[str, tuple[float, float]],
    base_params,
    population: int = 20,
    generations: int = 15,
    mutation_rate: float = 0.2,
    elite: int = 2,
    tournament: int = 3,
    seed: int = 0,
    objective: str = "sharpe",
    bars_per_year: int | None = None,
    start: str | pd.Timestamp | None = None,
    evaluate: Callable[[dict], dict | None] | None = None,
    *,
    min_round_trips: int = 0,
    select: str = "score",
) -> dict:
    """
    Genetic algorithm on the parameters of `space` ({name: (minimum, maximum)}).

    A parameter is an integer if the field of `base_params` is an integer. Invalid combinations
    have score −∞ and are discarded by the selection. `history`
    is the best score after each generation (it does not fall, thanks to elitism).
    On equal scores `best` is the first combination evaluated: the elite's ordering
    is stable and the final choice takes the first maximum of the population.

    As in the grid, all the candidates are evaluated from the same start
    (reported in `start`): the latest of `start` and the longest warm-up
    of the space, searched at the extremes of each interval (it is assumed that
    the warm-up grows or falls monotonically with each parameter, as for
    the windows of averages and indicators).

    `evaluate` (optional) replaces the internal evaluation: it receives the decoded
    parameters (a dictionary in the order of `space`) and returns None for an
    invalid combination (score −∞) or a dictionary with a finite `score`,
    which becomes `best` if it wins. With `evaluate` the common start is not computed
    (`start` is None): whoever passes it chooses the period and data (e.g.
    `research.holdout_validation`, on the training only). It is called once per
    combination, like the internal evaluation. Without `evaluate` nothing changes.

    `min_round_trips` (0 = off): a row with a true `excluded` (also one from an external
    `evaluate`) is worth −∞ in the selection, but stays evaluated and cached. If the search finds no
    combination that is not excluded but has evaluated excluded ones: `NotEnoughTrades` (not `NoValidCombination`).

    `select` ("score" = as always): with "eb" the search is the same, with the same score (the correction
    needs all the candidates and cannot be the fitness); at the end `best` is, among all the valid evaluated
    combinations (the cache) with at least 2 closed trades and not excluded, the one with the highest corrected
    average return per trade (`eb_shrink`; on ties the first evaluated), and the result has `eb`
    (`m_pct`, `tau2`, `pool`). The rows of an external `evaluate` carry their own raw `eb` block. No row in the
    group: `NotEnoughTrades` or `NoTradeSpread`, as in `grid_search`.
    """
    _score({"sharpe_ratio": 0.0, "total_return_pct": 0.0}, objective)
    min_round_trips = check_min_round_trips(min_round_trips)
    check_select(select)
    if population < 4 or generations < 1 or not 0 <= mutation_rate <= 1 or not 1 <= elite < population:
        raise ValueError("Invalid genetic algorithm parameters.")
    _require_open(data, [getattr(base_params, "execution", "next_open")])
    # Keys of the space (always a number) plus those of the base that the space does not overwrite.
    _require_high_low(data, any(k in space or getattr(base_params, k, None) is not None
                                for k in (*EXIT_LIMITS, "trailing_channel_bars")))
    names, lo, hi, decode = _space_decoder(space, base_params)
    rng = np.random.default_rng(seed)
    cache: dict[tuple, dict | None] = {}
    common = None
    if evaluate is None:
        common = _common_start(strategy_cls, base_params, data, [{}] + _extremes(names, lo, hi, decode), start)

    def fitness(genes: np.ndarray) -> tuple[float, dict | None]:
        params = decode(genes)
        key = tuple(params.values())
        if key not in cache:
            if evaluate is None:
                cache[key] = _evaluate(strategy_cls, base_params, data, params, objective, bars_per_year, common,
                                       min_round_trips, select)
            else:
                cache[key] = evaluate(dict(params))
        r = cache[key]
        return (r["score"] if r and not r.get("excluded") else -np.inf), r

    pop = rng.uniform(lo, hi, size=(population, len(names)))
    scores = np.array([fitness(g)[0] for g in pop])
    history = []
    for _ in range(generations):
        order = np.argsort(-scores, kind="stable")
        children = [pop[i].copy() for i in order[:elite]]
        while len(children) < population:
            parents = []
            for _ in range(2):
                pick = rng.choice(population, size=tournament, replace=False)
                parents.append(pop[pick[np.argmax(scores[pick])]])
            mask = rng.random(len(names)) < 0.5
            child = np.where(mask, parents[0], parents[1])
            mutate = rng.random(len(names)) < mutation_rate
            child = child + mutate * rng.normal(0, 0.1 * (hi - lo))
            children.append(np.clip(child, lo, hi))
        pop = np.array(children)
        scores = np.array([fitness(g)[0] for g in pop])
        history.append(float(scores.max()))

    eb = None
    if select == "eb":
        valid = [r for r in cache.values() if r is not None]       # all the valid combinations, in evaluation order
        if not valid:
            raise NoValidCombination("No valid combination found in the given space.")
        eb = apply_eb(valid)
        if eb is None:
            raise eb_empty_pool(valid, min_round_trips)
        best = valid[eb_best(valid)]
        return {"best": best, "history": history, "evaluations": len(cache), "objective": objective,
                "start": None if common is None else time_formatter(data.index)(common), "eb": eb}
    best_score, best = fitness(pop[int(np.argmax(scores))])
    if (best is not None and best.get("excluded")) or (
            best is None and any(r and r.get("excluded") for r in cache.values())):
        raise NotEnoughTrades(NOT_ENOUGH_TRADES.format(n=min_round_trips))
    if best is None:
        raise NoValidCombination("No valid combination found in the given space.")
    return {"best": best, "history": history, "evaluations": len(cache), "objective": objective,
            "start": None if common is None else time_formatter(data.index)(common)}


def sma_grid_vectorized(
    data: pd.DataFrame,
    shorts: Sequence[int],
    longs: Sequence[int],
    base_params,
    objective: str = "sharpe",
    bars_per_year: int | None = None,
    start: str | pd.Timestamp | None = None,
) -> list[dict]:
    """
    Same grid as `grid_search(MovingAverageCrossover, …)`, computed in bulk.

    The moving averages are computed once per window (with pandas, like the
    strategy, to get the same comparisons), then signals, positions, costs,
    equity and metrics of all the short < long pairs live in numpy matrices
    (pairs × bars). Same rules and same formula as the backtest
    (`quant_model._returns_core`): position at t = signal of t-1, executed
    at the open of t or at the close of t-1 according to `base_params.execution`, `fee_bps`
    on the execution bar and `slippage_bps` on the executed price; trades are counted on the changes of the held position.

    As in `grid_search` all the pairs are evaluated from the same start:
    the latest of `start` (a date, optional) and the end of the longest
    warm-up in the grid (`long − 1` of the largest long window that fits in
    the data).

    With `position_size_pct` other than 100 the matrix is not enough (the share
    invested depends on each pair's history): the function hands the work
    to `grid_search`, with the same pairs and the same `start`. The same with
    stop loss, take profit or trailing stop active (exits that depend on the path).
    """
    from strategy.metrics import effective_bars_per_year

    _score({"sharpe_ratio": 0.0, "total_return_pct": 0.0}, objective)
    pairs = [(s, l) for s in shorts for l in longs if 1 <= s < l and l >= 2 and l <= len(data)]
    if not pairs:
        return []
    if float(getattr(base_params, "position_size_pct", 100.0)) != 100.0 or exit_levels(base_params):
        from strategy.quant_model import MovingAverageCrossover

        grid = {"short_window": [int(s) for s in shorts], "long_window": [int(l) for l in longs]}
        return grid_search(MovingAverageCrossover, data, grid, base_params, objective, bars_per_year, start)
    execution = check_execution(getattr(base_params, "execution", "next_open"))
    _require_open(data, [execution])
    close = data["close"].astype(float)
    n = len(close)
    windows = sorted({w for p in pairs for w in p})
    sma = {w: close.rolling(w, min_periods=w).mean().to_numpy() for w in windows}

    s_idx = np.array([p[0] for p in pairs])
    l_idx = np.array([p[1] for p in pairs])
    short_m = np.vstack([sma[w] for w in s_idx])
    long_m = np.vstack([sma[w] for w in l_idx])
    with np.errstate(invalid="ignore"):
        signal = ((short_m > long_m) & ~np.isnan(long_m)).astype(float)

    # Common start of the evaluation: the grid's longest warm-up or `start`, whichever is later.
    first = start_position(close.index, start)
    if first >= n:
        raise ValueError(f"No bar to evaluate: {n} bars, requested start {start!r}.")
    t0 = np.full(len(pairs), max(int(l_idx.max()) - 1, first))
    bar = np.arange(n)
    evaluated = bar[None, :] >= t0[:, None]
    bars = n - t0

    held = np.zeros_like(signal)
    held[:, 1:] = signal[:, :-1]
    held[bar[None, :] <= t0[:, None]] = 0.0                # no position up to and including the start
    close_np = close.to_numpy()
    check_close(close_np[int(t0.min()):], close.index[int(t0.min()):])
    open_np = data["open"].to_numpy(dtype=float) if "open" in data.columns else None
    ref, _ = _reference_price(close_np, open_np, execution)
    ret, turnover, _ = _returns_core(close_np, ref, held, base_params.fee_bps / 10_000,
                                     float(getattr(base_params, "slippage_bps", 0.0)) / 10_000)
    capital = float(base_params.initial_capital)
    equity = capital * np.cumprod(1 + ret, axis=1)         # flat at `capital` before t0

    if bars_per_year:
        bpy = np.full(len(pairs), int(bars_per_year), dtype=float)
    else:                                                  # measured on the evaluated bars of each pair
        measured = {int(t): effective_bars_per_year(close.index[int(t):]) for t in np.unique(t0)}
        bpy = np.array([measured[int(t)] for t in t0], dtype=float)
    years = np.maximum(bars / bpy, 1e-9)
    final = equity[:, -1]
    total = final / capital - 1
    with np.errstate(divide="ignore", invalid="ignore"):
        cagr = np.where(final > 0, (final / capital) ** (1 / years) - 1, -1.0)
    # Mean and standard deviation only on the evaluated bars.
    excess = ret - (base_params.risk_free_rate / bpy)[:, None]
    mean = (excess * evaluated).sum(axis=1) / bars
    std = np.sqrt((((excess - mean[:, None]) ** 2) * evaluated).sum(axis=1) / bars)
    with np.errstate(divide="ignore", invalid="ignore"):
        sharpe = np.where(std > 0, mean / std * np.sqrt(bpy), 0.0)
    max_dd = (equity / np.maximum.accumulate(equity, axis=1) - 1).min(axis=1)
    trades = (turnover != 0).sum(axis=1)

    out = []
    for i, (s, l) in enumerate(pairs):
        m = {
            "total_return_pct": round(float(total[i]) * 100, 2),
            "cagr_pct": round(float(cagr[i]) * 100, 2),
            "sharpe_ratio": round(float(sharpe[i]), 3),
            "max_drawdown_pct": round(float(max_dd[i]) * 100, 2),
            "num_trades": int(trades[i]),
            "round_trips": int(trades[i] // 2),            # entries and exits alternate, starting flat
        }
        score = _score(m, objective)
        if np.isfinite(score):
            out.append({"parameters": {"short_window": int(s), "long_window": int(l)},
                        "score": round(score, 6), "metrics": m, **sample_fields(m["round_trips"])})
    return sorted(out, key=lambda r: r["score"], reverse=True)


def _grid_pairs(n: int, shorts: Sequence[int], longs: Sequence[int]) -> list[tuple[int, int]]:
    """Pairs that `sma_grid_vectorized` evaluates: 1 <= short < long and long within the `n` bars."""
    return [(int(s), int(l)) for s in shorts for l in longs if 1 <= s < l and l >= 2 and l <= n]


def sma_grid_start(
    data: pd.DataFrame,
    shorts: Sequence[int],
    longs: Sequence[int],
    start: str | pd.Timestamp | None = None,
) -> pd.Timestamp:
    """
    First bar evaluated by `sma_grid_vectorized` with these windows: the latest of `start`
    and the end of the longest warm-up (`long − 1` of the largest long window that fits
    in the data). Used by whoever must reproduce a cell with `backtest(…, start=…)` or compute the
    Buy & Hold over the same period. `ValueError` if no short < long pair fits in the data.
    """
    pairs = _grid_pairs(len(data), shorts, longs)
    if not pairs:
        raise ValueError(f"No evaluable pair: at least one pair with short < long and long "
                                                  f"within the {len(data)} bars of the data is required.")
    first = start_position(data.index, start)
    if first >= len(data):
        raise ValueError(f"No bar to evaluate: {len(data)} bars, requested start {start!r}.")
    return data.index[max(max(l for _, l in pairs) - 1, first)]


def sma_grid_in_blocks(
    data: pd.DataFrame,
    shorts: Sequence[int],
    longs: Sequence[int],
    base_params,
    objective: str = "sharpe",
    bars_per_year: int | None = None,
    start: str | pd.Timestamp | None = None,
    max_matrix: int = 1_000_000,
) -> list[dict]:
    """
    `sma_grid_vectorized` with limited memory: if pairs × bars exceeds `max_matrix`, the
    grid is computed in blocks (one short window at a time, and its long ones in groups of
    `max_matrix // bars`), all from the same start (`sma_grid_start`). Same cells, same
    numbers and same order (from the best score) as the computation in a single matrix; the numpy
    matrices stay under `max_matrix` elements (≈ 8 MB each with the default value), even
    with many intraday candles on the 1 GB VM.
    """
    if max_matrix < 1:
        raise ValueError("max_matrix must be at least 1.")
    n = len(data)
    pairs = _grid_pairs(n, shorts, longs)
    if len(pairs) * max(n, 1) <= max_matrix:
        return sma_grid_vectorized(data, shorts, longs, base_params, objective, bars_per_year, start)
    common = sma_grid_start(data, shorts, longs, start)
    size = max(1, max_matrix // max(n, 1))
    out: list[dict] = []
    for s in dict.fromkeys(s for s, _ in pairs):
        mine = [l for t, l in pairs if t == s]
        for i in range(0, len(mine), size):
            out += sma_grid_vectorized(data, [s], mine[i:i + size], base_params, objective, bars_per_year, common)
    # Stable: on equal scores the order of the pairs stays, as in `sorted` of the single matrix.
    order = {p: i for i, p in enumerate(pairs)}
    out.sort(key=lambda r: order[(r["parameters"]["short_window"], r["parameters"]["long_window"])])
    return sorted(out, key=lambda r: r["score"], reverse=True)
