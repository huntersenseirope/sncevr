# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""
strategy/metrics.py
===================
Annualization factor, trade table and per-trade statistics.

Previously all the metrics were annualized with 252 bars a year, right only
for stocks with daily candles. With the bot's default configuration
(BTC-USD at 5 minutes, market open 24/7) CAGR, volatility, Sharpe and
Sortino came out wrong. Here the number of bars a year depends on the
interval and the market, or is measured from the series' dates.

Logic taken from Vibe-Trading (HKUDS), `agent/backtest/metrics.py`:
`calc_bars_per_year`, `effective_bars_per_year` and `win_rate_and_stats`
(commit 597d902, 23/11/2026). Code rewritten for QuantTradingSystem.

    Copyright (c) 2026 Vibe-Trading Contributors — MIT License
    https://github.com/HKUDS/Vibe-Trading/blob/main/LICENSE
"""

from __future__ import annotations

import math
import re
from typing import Any

import numpy as np
import pandas as pd

DEFAULT_BARS_PER_YEAR = 252

# Below this number of round trips the per-trade statistics say little (`sample_warning`).
MIN_TRADES_FOR_STATS = 30

# Trading days per year and session minutes per day.
#   crypto: 24/7          -> 365 days, 1440 minutes
# stocks: US exchange     -> 252 days, 6.5 h = 390 minutes
#   forex : 24/5          -> 260 days, 1440 minutes
_MARKETS: dict[str, tuple[int, int]] = {
    "crypto": (365, 1440),
    "stocks": (252, 390),
    "forex": (260, 1440),
}

# Duration of intraday candles in minutes (yfinance tokens).
_INTRADAY_MINUTES = {"1m": 1, "2m": 2, "5m": 5, "15m": 15, "30m": 30, "60m": 60, "90m": 90, "1h": 60}

# Bars per day on the exchange when the session does not divide into whole parts:
# Yahoo returns 7 hourly candles (9:30…15:30) and 5 of 90 minutes.
_STOCK_BARS_OVERRIDE = {"60m": 7, "1h": 7, "90m": 5}

# Candles that count calendar periods, whatever the market.
_CALENDAR_BARS_PER_YEAR = {"1wk": 52, "1mo": 12, "3mo": 4}

# Suffixes of Yahoo's crypto tickers (BTC-USD, ETH-USDT, …).
_CRYPTO_QUOTES = {"USD", "USDT", "USDC", "EUR", "GBP", "JPY", "BTC", "ETH"}


def normalize_interval(interval: str) -> str:
    """
    Maps an interval to yfinance tokens (lowercase).

    `1M` is a month and must be recognized before lowercasing, which
    would read it as a minute (same rule as Vibe-Trading).
    """
    token = str(interval or "1d").strip()
    if token == "1M":
        return "1mo"
    lower = token.lower()
    return {"1w": "1wk", "1mo": "1mo", "1wk": "1wk"}.get(lower, lower)


def infer_market(symbol: str) -> str:
    """Market of the symbol: `crypto` (BTC-USD), `forex` (EURUSD=X) or `stocks`."""
    s = (symbol or "").strip().upper()
    if s.endswith("=X"):
        return "forex"
    m = re.fullmatch(r"[A-Z0-9]+-([A-Z]+)", s)
    if m and m.group(1) in _CRYPTO_QUOTES:
        return "crypto"
    return "stocks"


def bars_per_year(interval: str = "1d", market: str = "stocks") -> int:
    """
    Number of bars in a year for the given interval and market.

    Examples: `1d` crypto = 365, `1d` stocks = 252, `5m` crypto = 365 × 288,
    `1h` stocks = 252 × 7, `1wk` = 52, `1mo` (or `1M`) = 12.
    """
    if market not in _MARKETS:
        raise ValueError(f"Unknown market: {market!r} (expected: {sorted(_MARKETS)})")
    key = normalize_interval(interval)
    if key in _CALENDAR_BARS_PER_YEAR:
        return _CALENDAR_BARS_PER_YEAR[key]
    days, session_minutes = _MARKETS[market]
    if key == "1d":
        return days
    if key == "5d":
        return max(days // 5, 1)
    minutes = _INTRADAY_MINUTES.get(key)
    if minutes is None:
        raise ValueError(f"Unsupported interval: {interval!r}")
    if market == "stocks" and key in _STOCK_BARS_OVERRIDE:
        return days * _STOCK_BARS_OVERRIDE[key]
    return days * (session_minutes // minutes)


def years_elapsed(index: Any) -> float:
    """
    Calendar years covered by the index: total seconds / (365.25 days).

    `total_seconds()` is used and not `.days`, which truncates the fraction of a day:
    72 hourly bars cover 2 days and 23 hours, not 2 days.
    """
    if len(index) < 2:
        return 0.0
    try:
        span = index[-1] - index[0]
        seconds = span.total_seconds()
    except (AttributeError, TypeError):
        return 0.0
    return seconds / 86_400.0 / 365.25


def effective_bars_per_year(index: Any, default: int = DEFAULT_BARS_PER_YEAR) -> int:
    """
    Bars per year measured on the series: observed bars / elapsed years.

    Used when the interval or the market are not known. Without measurable dates
    it returns `default`; a series shorter than a day counts as one
    year, so a curve of a few bars is annualized to its own return.
    """
    n = len(index)
    if n == 0:
        return default
    if n >= 2:
        try:
            index[-1] - index[0]
        except TypeError:
            return default
    calendar_days = years_elapsed(index) * 365.25
    years = calendar_days / 365.25 if calendar_days >= 1.0 else 1.0
    return int(n / years) if years > 0 else default


ROUND_TRIP_COLUMNS = ["entry_time", "exit_time", "entry_price", "exit_price", "bars", "gross_pct", "net_pct",
                      "pnl", "fees", "quantity", "mae_pct", "mfe_pct", "status", "exit_reason"]


def time_formatter(index: Any):
    """
    Function that writes an index date as text.

    If all the bars are at midnight (daily or slower data) the date is enough,
    `YYYY-MM-DD`; with intraday bars the time is needed too, otherwise bars
    of the same day would have the same label: `isoformat()` is used.
    """
    try:
        daily = bool((index == index.normalize()).all())
    except (AttributeError, TypeError):
        daily = True
    return (lambda ts: ts.strftime("%Y-%m-%d")) if daily else (lambda ts: ts.isoformat())


def _bar_position(index: pd.Index, ts) -> int:
    """Position of bar `ts`; with duplicate dates in the index, the first one."""
    loc = index.get_loc(ts)
    if isinstance(loc, slice):
        return int(loc.start)
    if isinstance(loc, np.ndarray):
        return int(np.argmax(loc))
    return int(loc)


def round_trip_rows(
    trades: pd.DataFrame,
    index: pd.Index | None = None,
    fee_bps: float = 0.0,
    initial_capital: float | None = None,
    high: pd.Series | None = None,
    low: pd.Series | None = None,
    close: pd.Series | None = None,
    execution: str = "next_open",
    exposure: float = 1.0,
) -> list[dict]:
    """
    Trade table: one row (dictionary) for every BUY, closed by the following
    SELL. `round_trip_table` gives the same rows as a DataFrame; the
    statistics use the rows directly, without building the DataFrame at
    every backtest of a grid.

    `trades` has a datetime index and columns `side` and `price` (executed price,
    slippage included). With c = fee_bps / 10000, paid at entry and at exit:

        gross_pct = P_out / P_in − 1
        net_pct   = (P_out / P_in) · (1 − c)² − 1

    Percentages in percentage points. With `initial_capital` at every entry
    the `exposure` share of the capital is invested (1 = everything, as in the backtest
    at 100%; `position_size_pct / 100` otherwise): `quantity`, `pnl` and `fees`
    in currency, and the sum of the `pnl` is the change in equity. `gross_pct`,
    `net_pct`, `mae_pct` and `mfe_pct` are on the capital invested in the trade and
    do not depend on `exposure`. `bars` (bars between entry and exit) requires `index`.

    A BUY without a SELL is the trade still open: `status = "open"`, exit
    at the last `close` with only the entry commission (without `close` the
    exit fields stay empty).

    `exit_reason` is the reason for the exit, from the trades' `reason` column
    (`signal` if missing; None for the open trade). With a protective exit
    (stop, target, trailing) the exit bar counts only up to the exit price,
    with both executions: the rest of the bar comes after.

    `mae_pct` / `mfe_pct` are the worst and best deviation from the entry
    price touched during the trade, from `low` and `high` (empty if missing).
    Only the prices between entry and exit count: with `next_open` the bars from
    the entry one to the one before the exit, plus the exit price (the
    rest of the exit bar comes after the sale); with `close` the bars
    after the entry one up to and including the exit one.
    """
    c = fee_bps / 10_000
    lo = low.to_numpy(dtype=float) if (low is not None and high is not None and index is not None) else None
    hi = high.to_numpy(dtype=float) if lo is not None else None
    capital = float(initial_capital) if initial_capital is not None else None
    rows: list[dict] = []

    def add(entry_ts, entry_price: float, exit_ts, exit_price: float | None, closed: bool,
            reason: str | None = None) -> None:
        nonlocal capital
        i_in = _bar_position(index, entry_ts) if index is not None else None
        i_out = _bar_position(index, exit_ts) if index is not None and exit_ts is not None else None
        gross = net = None
        if exit_price is not None:
            gross = exit_price / entry_price - 1
            net = (1 + gross) * (1 - c) * ((1 - c) if closed else 1.0) - 1
        quantity = pnl = fees = None
        if capital is not None:
            invested = capital * exposure                      # share of the cash put into the trade
            quantity = invested * (1 - c) / entry_price
            fees = invested * c
            if net is not None:
                pnl = invested * net
                if closed:
                    fees += quantity * exit_price * c
                    capital += pnl
        mae = mfe = None
        if lo is not None and exit_price is not None and i_out is not None:
            if execution == "next_open":
                first, stop = i_in, (i_out if closed else i_out + 1)
            else:
                first, stop = i_in + 1, i_out + 1
            if closed and reason not in (None, "signal"):     # exit inside the bar: the rest does not count
                stop = i_out
            worst, best = min(entry_price, exit_price), max(entry_price, exit_price)
            if stop > first:
                worst = min(worst, float(np.nanmin(np.append(lo[first:stop], worst))))
                best = max(best, float(np.nanmax(np.append(hi[first:stop], best))))
            mae, mfe = (worst / entry_price - 1) * 100, (best / entry_price - 1) * 100
        rows.append({
            "entry_time": entry_ts, "exit_time": exit_ts, "entry_price": entry_price, "exit_price": exit_price,
            "bars": (i_out - i_in) if i_out is not None else None,
            "gross_pct": gross * 100 if gross is not None else None,
            "net_pct": net * 100 if net is not None else None,
            "pnl": pnl, "fees": fees, "quantity": quantity, "mae_pct": mae, "mfe_pct": mfe,
            "status": "closed" if closed else "open",
            "exit_reason": (reason or "signal") if closed else None,
        })

    entry_price, entry_time = None, None
    # zip over the columns and not iterrows: the table is built at every backtest of a grid.
    reasons = trades["reason"].tolist() if "reason" in trades.columns else [None] * len(trades)
    for ts, side, price, reason in zip(trades.index, trades["side"].tolist(), trades["price"].tolist(), reasons):
        if side == "BUY":
            entry_price, entry_time = float(price), ts
        elif entry_price is not None:
            add(entry_time, entry_price, ts, float(price), closed=True, reason=reason)
            entry_price, entry_time = None, None
    if entry_price is not None:                               # trade still open at the end of the period
        if close is not None and len(close):
            add(entry_time, entry_price, close.index[-1], float(close.iloc[-1]), closed=False)
        else:
            add(entry_time, entry_price, None, None, closed=False)

    return rows


def round_trip_table(
    trades: pd.DataFrame,
    index: pd.Index | None = None,
    fee_bps: float = 0.0,
    initial_capital: float | None = None,
    high: pd.Series | None = None,
    low: pd.Series | None = None,
    close: pd.Series | None = None,
    execution: str = "next_open",
    exposure: float = 1.0,
) -> pd.DataFrame:
    """The rows of `round_trip_rows` as a DataFrame (columns `ROUND_TRIP_COLUMNS`, empty = NaN)."""
    rows = round_trip_rows(trades, index, fee_bps, initial_capital, high, low, close, execution, exposure)
    table = pd.DataFrame(rows, columns=ROUND_TRIP_COLUMNS)
    numeric = [c_ for c_ in ROUND_TRIP_COLUMNS if c_ not in ("entry_time", "exit_time", "status", "exit_reason")]
    table[numeric] = table[numeric].astype(float)             # None -> NaN, the same with pandas 2 and 3
    return table


def round_trip_stats(trades: pd.DataFrame, index: pd.Index | None = None, fee_bps: float = 0.0) -> dict:
    """
    Statistics on complete round trips (BUY followed by SELL), net of
    commissions: each trade returns `(P_out / P_in) · (1 − c)² − 1` with
    c = fee_bps / 10000 (with `fee_bps = 0` they are the gross values). They are computed
    from the rows of `round_trip_rows`, the same as `round_trip_table`.

    `trades` has a datetime index and columns `side` and `price`. A BUY without a
    following SELL (position still open) does not enter the statistics: it is
    counted in `open_trades`. `index` is the index of the backtest bars and
    is used only for the average duration in bars.

    As in Vibe-Trading `win_rate_and_stats`: profit factor and gain/loss
    ratio are `None` when no trade lost, because they
    divide by the losses (0 would make the result look terrible).

    From TradeTracer's summary (logic only), always on the net values:
    * `expectancy_pct` = (won / n) · average gain − (lost / n) · |average loss|;
    * `accuracy_magnitude_pct` = gross profit / (gross profit + |gross loss|),
      `accuracy_frequency_pct` = winning trades / total (it is the win rate);
    * `max_consecutive_wins`, `best_trade_pct`, `worst_trade_pct`;
    * `fragility_ratio`: with g = median gain of the winning trades, the tail
      losses are those with |loss| >= 3·g; fragility = (maximum tail loss / g)
      × (number of tail losses / number of trades). 0 without tail losses,
      `None` without winning trades (g does not exist).

    `sample_warning` is true with fewer than `MIN_TRADES_FOR_STATS` (30) round trips:
    the sample is too small to trust win rate and expectancy
    (see `trade_confidence` for the interval).
    """
    rows = round_trip_rows(trades, index, fee_bps)
    closed = [r for r in rows if r["status"] == "closed"]
    pnl = [r["net_pct"] / 100 for r in closed]
    holding = [int(r["bars"]) for r in closed] if index is not None else []

    n = len(pnl)
    wins = [p for p in pnl if p > 0]
    losses = [p for p in pnl if p < 0]
    avg_win = sum(wins) / len(wins) if wins else 0.0
    avg_loss = sum(losses) / len(losses) if losses else 0.0
    gross_loss = abs(sum(losses))

    max_consec = cur = 0
    max_consec_wins = cur_wins = 0
    for p in pnl:
        cur = cur + 1 if p < 0 else 0
        max_consec = max(max_consec, cur)
        cur_wins = cur_wins + 1 if p > 0 else 0
        max_consec_wins = max(max_consec_wins, cur_wins)

    gross_profit = sum(wins)
    expectancy = (len(wins) / n * avg_win - len(losses) / n * abs(avg_loss)) if n else None
    magnitude = gross_profit / (gross_profit + gross_loss) if n and gross_profit + gross_loss > 1e-12 else None

    fragility = None
    if wins:
        median_gain = float(np.median(wins))
        # Threshold included (>=): the margin keeps float rounding from excluding |loss| = 3·g.
        tail = [abs(p) for p in losses if abs(p) >= 3 * median_gain - 1e-12]
        fragility = max(tail) / median_gain * len(tail) / n if tail else 0.0

    return {
        "round_trips": n,
        "sample_warning": n < MIN_TRADES_FOR_STATS,
        "open_trades": int(len(rows) - n),
        "win_rate_pct": round(len(wins) / n * 100, 2) if n else None,
        "avg_win_pct": round(avg_win * 100, 2) if wins else None,
        "avg_loss_pct": round(avg_loss * 100, 2) if losses else None,
        "avg_trade_pct": round(sum(pnl) / n * 100, 2) if n else None,
        "profit_loss_ratio": round(avg_win / abs(avg_loss), 4) if losses else None,
        "profit_factor": round(sum(wins) / gross_loss, 4) if gross_loss > 1e-12 else None,
        "max_consecutive_losses": max_consec,
        "max_consecutive_wins": max_consec_wins,
        "expectancy_pct": round(expectancy * 100, 4) if expectancy is not None else None,
        "accuracy_magnitude_pct": round(magnitude * 100, 2) if magnitude is not None else None,
        "accuracy_frequency_pct": round(len(wins) / n * 100, 2) if n else None,
        "best_trade_pct": round(max(pnl) * 100, 2) if n else None,
        "worst_trade_pct": round(min(pnl) * 100, 2) if n else None,
        "fragility_ratio": round(fragility, 4) if fragility is not None else None,
        "avg_holding_bars": round(sum(holding) / len(holding), 1) if holding else None,
    }


def trade_confidence(pnl, resamples: int = 2000, seed: int = 12345) -> dict:
    """
    95% bootstrap interval of expectancy and win rate, from the net PnL per trade.

    `pnl` are the net returns of the closed round trips, in percentage points
    (the `net_pct` column of `round_trip_table`). The trades are resampled with
    replacement `resamples` times and the 2.5 and 97.5 percentiles are taken
    of the mean (expectancy is the mean PnL per trade) and of the share of
    winning trades. With fewer than two trades the intervals are `None`.

    The generator is `np.random.RandomState`: its sequence is fixed across
    numpy versions, so with the same seed server and browser (Pyodide)
    give the same interval.
    """
    if resamples < 1:
        raise ValueError("resamples must be at least 1.")
    values = np.asarray(list(pnl), dtype=float)
    values = values[~np.isnan(values)]
    n = len(values)
    if n < 2:
        return {"expectancy_ci95_pct": None, "win_rate_ci95_pct": None}
    rng = np.random.RandomState(seed)
    sample = values[rng.randint(0, n, size=(resamples, n))]
    expectancy = np.percentile(sample.mean(axis=1), [2.5, 97.5])
    win_rate = np.percentile((sample > 0).mean(axis=1) * 100, [2.5, 97.5])
    return {
        "expectancy_ci95_pct": [round(float(expectancy[0]), 4), round(float(expectancy[1]), 4)],
        "win_rate_ci95_pct": [round(float(win_rate[0]), 2), round(float(win_rate[1]), 2)],
    }


# ============================================================ Relative metrics and drawdown
# Numbers only, on the already computed curves (after the fact): none enters the signal or the bot. Texts, thresholds,
# rounding and JSON are in web/report.py (`relative_metrics`, `risk_profile`).

RELATIVE_ZERO_STD = 1e-12          # standard deviation per bar below which a series is «without variation»
# Annual tracking error (in %) below which the information ratio is not defined: with the event-driven engine a strategy
# always invested has active returns of pure rounding (std ~1e-8) and a random IR. Taken from web/report.py.
RELATIVE_MIN_TRACKING_ERROR_PCT = 0.01


def bar_returns(curve) -> np.ndarray:
    """curve[1:] / curve[:-1] − 1 (float64); the first bar has no return. 0/0 and x/0 give NaN and inf."""
    values = np.asarray(curve, dtype=float)
    if len(values) < 2:
        return np.empty(0, dtype=float)
    with np.errstate(divide="ignore", invalid="ignore"):
        return values[1:] / values[:-1] - 1


def relative_stats(strategy_curve, benchmark_curve, bars_per_year: int, risk_free_rate: float = 0.0) -> dict:
    """
    Beta, Jensen's alpha, correlation, tracking error and information ratio of the strategy against Buy & Hold,
    from curves aligned by position and of the same length (equity and Buy & Hold of the
    result, both starting from bar t0): otherwise `ValueError`.

    Returns **per bar** from bar t0+1 (`bar_returns`: bar t0, where Buy & Hold is not yet
    invested, has no return). Pairs with a non-finite value (zero or non-finite equity) are removed
    (`dropped_bars`); `bars` = pairs used. Excesses = return − `risk_free_rate / bars_per_year`, means and
    variances with ddof=0, like Sharpe in `compute_metrics`:

    - beta = cov(excesses) / var(B&H excess); None if the B&H std is below `RELATIVE_ZERO_STD` (`flat_benchmark`);
    - annual alpha = (mean strategy excess − beta × mean B&H excess) × bars a year; None without beta;
    - correlation = cov / (std × std), in [−1, 1]; None if either std is below `RELATIVE_ZERO_STD`
      (`flat_strategy` for the strategy);
    - active returns = strategy − B&H: annual tracking error = std × √bars a year, annual active return =
      mean × bars a year, information ratio = mean / std × √bars a year, None with an annual tracking error
      below `RELATIVE_MIN_TRACKING_ERROR_PCT`.

    Unrounded fractions. With fewer than 2 bars everything is None (`bars` and `dropped_bars` stay numbers).
    """
    s = np.asarray(strategy_curve, dtype=float)
    b = np.asarray(benchmark_curve, dtype=float)
    if len(s) != len(b):
        raise ValueError(f"Curves of different length: strategy {len(s)}, Buy & Hold {len(b)}.")
    rs, rb = bar_returns(s), bar_returns(b)
    ok = np.isfinite(rs) & np.isfinite(rb)
    rs, rb = rs[ok], rb[ok]
    n = len(rs)
    out = {"bars": int(n), "dropped_bars": int((~ok).sum()), "beta": None, "alpha_annual": None, "correlation": None,
           "tracking_error_annual": None, "information_ratio": None, "active_return_annual": None,
           "flat_benchmark": None, "flat_strategy": None}
    if n < 2:
        return out
    bpy = float(bars_per_year)
    rf = float(risk_free_rate) / bpy
    xs, xb = rs - rf, rb - rf
    ms, mb = float(xs.mean()), float(xb.mean())
    ds, db = xs - ms, xb - mb
    cov = float(np.mean(ds * db))
    var_s, var_b = float(np.mean(ds * ds)), float(np.mean(db * db))
    std_s, std_b = math.sqrt(var_s), math.sqrt(var_b)
    flat_b, flat_s = std_b < RELATIVE_ZERO_STD, std_s < RELATIVE_ZERO_STD
    beta = None if flat_b else cov / var_b
    active = rs - rb
    ma = float(active.mean())
    sa = math.sqrt(float(np.mean((active - ma) ** 2)))
    te = sa * math.sqrt(bpy)
    out.update({
        "beta": beta,
        "alpha_annual": None if beta is None else (ms - beta * mb) * bpy,
        "correlation": None if flat_b or flat_s else min(1.0, max(-1.0, cov / (std_s * std_b))),
        "tracking_error_annual": te,
        "information_ratio": ma / sa * math.sqrt(bpy) if te * 100 >= RELATIVE_MIN_TRACKING_ERROR_PCT else None,
        "active_return_annual": ma * bpy,
        "flat_benchmark": bool(flat_b),
        "flat_strategy": bool(flat_s),
    })
    return out


def drawdown_episodes(equity) -> list[dict]:
    """
    Episodes below the maximum: `[{"peak", "start", "trough", "end", "recovery", "depth"}]`,
    integer positions in the curve, `depth` ≤ 0 (fraction).

    Below the maximum = equity < previous maximum (the same strict rule as `max_drawdown_duration_bars` in
    `compute_metrics`); an episode is a maximal sequence of bars below the maximum, `start`…`end`. `peak` =
    `start − 1`, the last bar at the maximum before the decline; `recovery` = `end + 1`, the first bar again
    ≥ that maximum (getting back to it is enough), None if at the end of the series the equity is still below; `trough` = first bar of the minimum
    of equity / maximum − 1 in the episode, `depth` that minimum. NaN values do not count as bars below the maximum.
    """
    values = np.asarray(equity, dtype=float)
    n = len(values)
    if n == 0:
        return []
    peak = np.fmax.accumulate(values)
    with np.errstate(divide="ignore", invalid="ignore"):
        under = values < peak
        dd = values / peak - 1
    edges = np.diff(np.r_[0, under.astype(np.int8), 0])
    starts = np.flatnonzero(edges == 1)
    ends = np.flatnonzero(edges == -1) - 1
    out = []
    for start, end in zip(starts.tolist(), ends.tolist()):
        trough = start + int(np.argmin(dd[start:end + 1]))
        out.append({"peak": start - 1, "start": start, "trough": trough, "end": end,
                    "recovery": end + 1 if end + 1 < n else None, "depth": float(dd[trough])})
    return out
