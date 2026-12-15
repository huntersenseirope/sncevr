# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""
web/static_api.py
=================
`/api/backtest` and `/api/backtest/costs` without a server: the dashboard on GitHub
Pages runs this module in the browser with Pyodide, with the same strategy,
backtest and metrics code as the FastAPI server.

Prices come from the daily snapshot published with the site
(`data/<SYMBOL>.csv`, updated by GitHub Actions); for a symbol without a
snapshot, or for an interval other than `1d`, the mock series is used, as the
server does when Yahoo does not answer. Same parameters, defaults, limits and
errors as the endpoints (ValueError -> error message; `DatasetUnavailableError`
-> the 404 of `dataset=` when today's data does not have the requested fingerprint).
"""

from __future__ import annotations

import io
import math
import re

import pandas as pd

from strategy import fitness
from strategy.quant_model import (
    EXECUTIONS,
    StrategyParams,
    resolve_position_size,
    strategy_from_params,
)
from utils.data_fetcher import (
    BACKTEST_PERIODS,
    backtest_bars_per_year,
    check_bar_count,
    generate_mock_ohlcv,
    max_period,
    normalize_ohlcv,
    resolve_backtest_range,
)
from execution.trades import trades_from_orders
from web.bot_results import daily_response, parse_equity_csv, profit_response, trades_response
from web.report import (
    LENS_MOCK_REASON,
    backtest_response,
    check_dataset,
    check_lens_request,
    lens_levels,
    lens_spec,
    parse_dataset,
    parse_flag,
    parse_strategy_query,
    rating_daily_spec,
    strategies_response,
)
from web.rating import STATIC_INTRADAY_REASON, parse_rating_query, rating_response

# Defaults: the same as `config.Settings` without environment variables, i.e. the
# bot's starting configuration (a test compares them). In the browser `config.py` does not exist.
DEFAULT_SYMBOL = "BTC-USD"
DEFAULT_INTERVAL = "5m"
DEFAULT_PERIOD = "5d"
DEFAULT_SHORT_WINDOW = 20
DEFAULT_LONG_WINDOW = 50
INITIAL_CAPITAL = 10_000.0
DEFAULT_FEE_BPS = 5.0
DEFAULT_SLIPPAGE_BPS = 0.0
DEFAULT_POSITION_SIZE_PCT = 100.0
DEFAULT_TRADE_QUANTITY = 0.0          # Settings' TRADE_QUANTITY: 0 = share of the cash
# Sizing: SIZER, SIZER_RISK_PCT, SIZER_ATR_MULT, SIZER_ATR_WINDOW of Settings.
DEFAULT_SIZER = "auto"
DEFAULT_RISK_PCT = 1.0
DEFAULT_ATR_MULT = 2.0
DEFAULT_ATR_WINDOW = 14
MIN_INITIAL_CAPITAL = 1.0
MAX_INITIAL_CAPITAL = 1e12
PERIODS = set(BACKTEST_PERIODS)
_OFFSETS = {"1d": pd.DateOffset(days=1), "5d": pd.DateOffset(days=5), "7d": pd.DateOffset(days=7),
            "1mo": pd.DateOffset(months=1), "60d": pd.DateOffset(days=60), "3mo": pd.DateOffset(months=3),
            "6mo": pd.DateOffset(months=6), "1y": pd.DateOffset(years=1), "2y": pd.DateOffset(years=2),
            "5y": pd.DateOffset(years=5), "10y": pd.DateOffset(years=10)}


def _int(params: dict, name: str, default: int, lo: int, hi: int) -> int:
    raw = params.get(name, default)
    try:
        value = int(str(raw).strip())
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer, received {raw!r}") from exc
    if not lo <= value <= hi:
        raise ValueError(f"{name} must be between {lo} and {hi}, received {value}")
    return value


def _channel_int(params: dict) -> int:
    """
    `trailing_channel_bars` as the API reads it (pydantic): ASCII digits, sign and edge spaces tolerated, and «2.0» (zeros
    after the point) counts as 2; non-ASCII digits («٣», «５») or anything else are an error. Limits 2-200 like `_int`.
    """
    import re

    raw = params.get("trailing_channel_bars")
    text = str(raw).strip()
    if re.fullmatch(r"[+-]?\d+\.0+", text, re.ASCII):
        text = text.split(".")[0]
    if not text.isascii():
        raise ValueError(f"trailing_channel_bars must be an integer, received {raw!r}")
    return _int({"trailing_channel_bars": text}, "trailing_channel_bars", 0, 2, 200)


def parse_params(params: dict) -> tuple[str, str, str, StrategyParams]:
    """
    Same limits and same defaults as main.py's Queries: (symbol, period, interval, parameters).
    The parameters are the dataclass of the strategy chosen with `strategy` (`parse_strategy_query`):
    without it, the moving averages' `StrategyParams` as always.
    """
    raw_symbol = str(params.get("symbol", DEFAULT_SYMBOL))
    symbol = raw_symbol.strip()
    # Like the API: the length is counted on the received value, then edge spaces are removed.
    if not (1 <= len(raw_symbol) <= 20 and symbol):
        raise ValueError("The symbol must have 1 to 20 characters.")
    # No cleaning, like the API; what is missing follows the same rule (resolve_backtest_range).
    period, interval = params.get("period"), params.get("interval")
    period, interval = resolve_backtest_range(
        None if period is None else str(period), None if interval is None else str(interval),
        DEFAULT_PERIOD, DEFAULT_INTERVAL)
    try:
        fee = float(params.get("fee_bps", DEFAULT_FEE_BPS))
    except ValueError as exc:
        raise ValueError("fee_bps must be a number") from exc
    if not 0 <= fee <= 500:
        raise ValueError("fee_bps must be between 0 and 500")
    try:
        slippage = float(params.get("slippage_bps", DEFAULT_SLIPPAGE_BPS))
    except ValueError as exc:
        raise ValueError("slippage_bps must be a number") from exc
    if not 0 <= slippage <= 500:
        raise ValueError("slippage_bps must be between 0 and 500")
    try:
        capital = float(params.get("initial_capital", INITIAL_CAPITAL))
    except ValueError as exc:
        raise ValueError("initial_capital must be a number") from exc
    if not (math.isfinite(capital) and MIN_INITIAL_CAPITAL <= capital <= MAX_INITIAL_CAPITAL):
        raise ValueError(f"initial_capital must be between {MIN_INITIAL_CAPITAL:g} and {MAX_INITIAL_CAPITAL:g}")
    size = None                                                # None: the bot's share, like the API
    if "position_size_pct" in params and params["position_size_pct"] is not None:
        try:
            size = float(params["position_size_pct"])
        except ValueError as exc:
            raise ValueError("position_size_pct must be a number") from exc
        if not 0 < size <= 100:                                # like Query(gt=0, le=100); NaN included
            raise ValueError("position_size_pct must be greater than 0 and at most 100")
    exits = {}                                                 # like the API's Query: gt=0, lt=100 (le=1000)
    for name, hi, inclusive in (("stop_loss_pct", 100.0, False), ("take_profit_pct", 1000.0, True),
                                ("trailing_pct", 100.0, False)):
        if params.get(name) is None:
            continue
        try:
            value = float(params[name])
        except ValueError as exc:
            raise ValueError(f"{name} must be a number") from exc
        if not (0 < value and (value <= hi if inclusive else value < hi)):     # NaN included
            raise ValueError(f"{name} must be greater than 0 and " + (f"at most {hi:g}" if inclusive
                                                                       else f"less than {hi:g}"))
        exits[name] = value
    if params.get("trailing_channel_bars") is not None:        # like Query(ge=2, le=200): integer
        exits["trailing_channel_bars"] = _channel_int(params)
    execution = str(params.get("execution", "next_open"))      # no cleaning, like the API's Query
    if execution not in EXECUTIONS:
        raise ValueError(f"execution must be one of {list(EXECUTIONS)}, received {execution!r}")
    common = {"initial_capital": capital, "fee_bps": fee, "execution": execution, "slippage_bps": slippage,
              "position_size_pct": resolve_position_size(size, DEFAULT_POSITION_SIZE_PCT), **exits}
    # SMA windows with `_int` as always (the API converts them with pydantic's Queries), only if present: with
    # another strategy a window is an unknown parameter (`parse_strategy_query`).
    windows = {name: _int(params, name, 0, lo, hi)
               for name, lo, hi in (("short_window", 1, 400), ("long_window", 2, 500)) if name in params}
    strat = parse_strategy_query(params, common, mapped=windows, defaults={
        "moving_average_crossover": {"short_window": DEFAULT_SHORT_WINDOW, "long_window": DEFAULT_LONG_WINDOW}})
    return symbol, period, interval, strat


def slice_period(data: pd.DataFrame, period: str) -> pd.DataFrame:
    """The last bars of the period, like Yahoo Finance's `period`."""
    if period == "max" or data.empty:
        return data
    last = data.index[-1]
    start = pd.Timestamp(year=last.year, month=1, day=1) if period == "ytd" else last - _OFFSETS[period]
    return data[data.index >= start]


def load_data(symbol: str, period: str, csv_text: str | None, interval: str = "1d") -> tuple[pd.DataFrame, str]:
    """
    Published snapshot if there is one, otherwise mock series (like the server without Yahoo).

    The snapshot is daily: it applies only to `interval="1d"`. For the other
    intervals the serverless site has no real data and uses the mock series,
    declared in `data_source` (like the API with `DATA_SOURCE=mock`).
    """
    if csv_text and interval == "1d":
        frame = pd.read_csv(io.StringIO(csv_text), index_col=0, parse_dates=True)
        return slice_period(normalize_ohlcv(frame), period), "snapshot"
    return generate_mock_ohlcv(symbol, period, interval), "mock"


def _run(params: dict, csv_text: str | None):
    symbol, period, interval, strat = parse_params(params)
    # `dataset`: same order of errors as the API (after the backtest parameters);
    # the site has only today's data, so a different fingerprint is DatasetUnavailableError (404).
    dataset = parse_dataset(params.get("dataset"))
    data, source = load_data(symbol, period, csv_text, interval)
    check_bar_count(len(data), period, interval)
    check_dataset(dataset, data, symbol.upper(), interval, period)
    bpy = backtest_bars_per_year(symbol, interval, source)
    tail = {"symbol": symbol.upper(), "interval": interval, "period": period, "data_source": source}
    return strategy_from_params(strat), data, bpy, tail


# Integers as the API's `int` Query accepts them (pydantic, lax mode, from text): edge spaces, sign,
# ASCII digits with «_» between one digit and the next, at most a decimal part of zeros only («10.0», «10.00»).
# No «10.», «1e1», «10.5» or non-ASCII digits («١٠», «１０»), which Python's int() would accept.
_INT_TEXT = re.compile(r"[+-]?[0-9](?:_?[0-9])*(?:\.0+)?")


def _window(raw) -> int:
    """`atr_window` as the API's `int` Query converts it (pydantic): otherwise ValueError."""
    text = str(raw).strip()
    if not _INT_TEXT.fullmatch(text):
        raise ValueError(f"atr_window must be an integer, received {raw!r}")
    return int(text.split(".")[0])


def _float(raw, name: str) -> float:
    """
    Number as the API's `float` Query converts it: Python's float(), but only with ASCII characters after
    removing edge spaces (pydantic rejects non-ASCII digits, which float() would accept).
    """
    text = str(raw).strip()
    try:
        if not text.isascii():
            raise ValueError(text)
        return float(text)
    except ValueError as exc:
        raise ValueError(f"{name} must be a number") from exc


def parse_engine(params: dict) -> tuple[str, float, dict, str | None]:
    """
    `engine`, `trade_quantity` and sizing (`sizer`, `risk_pct`, `atr_mult`,
    `atr_window`, plus `daily_loss_pct` and `daily_profit_pct`, only if requested) of GET /api/backtest (only there: costs and studies stay vectorized). Default
    engine `auto` (events with a quantity > 0 or with sizer=volatility), no cleaning of the text
    of engine and sizer, like the API's Queries; the defaults are those of `Settings` without environment
    variables (`DEFAULT_*`). A text that is not a number is an error here (the API gives pydantic's 422);
    the limits and combinations are checked by `web.report.check_sizing`, the same code as the API.
    Returns (engine, quantity, raw sizing for `backtest_response`, lens): the lens
    is the raw text of `lens` (None if absent), which `web.report.check_lens_request` checks.
    """
    engine = str(params.get("engine", "auto"))
    raw = params.get("trade_quantity")
    quantity = DEFAULT_TRADE_QUANTITY
    if raw is not None:
        quantity = _float(raw, "trade_quantity")
    sizing = {"sizer": str(params.get("sizer", DEFAULT_SIZER)), "risk_pct": DEFAULT_RISK_PCT,
              "atr_mult": DEFAULT_ATR_MULT, "atr_window": DEFAULT_ATR_WINDOW}
    for name in ("risk_pct", "atr_mult"):
        if params.get(name) is not None:
            sizing[name] = _float(params[name], name)
    if params.get("atr_window") is not None:
        sizing["atr_window"] = _window(params["atr_window"])
    for name in ("daily_loss_pct", "daily_profit_pct"):            # only if asked
        if params.get(name) is not None:
            sizing[name] = _float(params[name], name)
    lens = params.get("lens")
    return engine, quantity, sizing, (None if lens is None else str(lens))


def _lens(params: dict, lens: str | None) -> dict | None:
    """
    `LensSpec` of the requested lens, checked like the API: after the backtest parameters and
    `dataset`, before the data (same 422 texts). Without a server there are no real intraday candles: a usable
    lens always has the reason `LENS_MOCK_REASON`, without generating data, like the API with `DATA_SOURCE=mock`.
    """
    if lens is None or lens == "off":                 # no lens: nothing to check (earlier response)
        return None
    _, period, interval, strat = parse_params(params)
    parse_dataset(params.get("dataset"))
    lens_interval, reason = check_lens_request(lens, interval, lens_levels(strat))
    if lens_interval is None and reason is None:
        return None
    if lens_interval is None:
        return lens_spec(lens, max_period(period, lens), reason=reason)
    return lens_spec(lens_interval, max_period(period, lens_interval),
                     reason=LENS_MOCK_REASON.format(lens=lens_interval))


def _rating_mode(params: dict) -> str:
    """
    Mode of `rating_filter`, checked like the API (`check_rating_filter`: spaces and capitals tolerated,
    empty = off, anything else = `ValueError` with the same text as the 422). Like `_lens`, after the backtest parameters and
    `dataset` and before the data.
    """
    from strategy.quant_model import check_rating_filter

    raw = params.get("rating_filter")
    if raw is None:
        return "off"
    parse_params(params)
    parse_dataset(params.get("dataset"))
    return check_rating_filter(str(raw))


def backtest(params: dict, csv_text: str | None) -> dict:
    """Like GET /api/backtest (also with `engine=events`, the `lens` lens and the `rating_filter` consensus filter)."""
    engine, quantity, sizing, lens = parse_engine(params)
    costs = parse_flag(params.get("costs_breakdown"), "costs_breakdown")   # cost breakdown only on request
    spec = _lens(params, lens)
    mode = _rating_mode(params)
    strategy, data, bpy, tail = _run(params, csv_text)
    rating = None
    if mode != "off":
        from dataclasses import replace

        strategy = type(strategy)(replace(strategy.params, rating_filter=mode))
        # Without a server the daily has the same bars; another interval has no real 1d candles: filter off.
        rating = rating_daily_spec(mode, tail.get("interval"), data, tail.get("data_source"))
    # Like /api/backtest: result of the chosen engine, assumptions, fingerprint, Buy & Hold and chart bars.
    return backtest_response(strategy, data, bpy, tail, engine, quantity, costs, sizing, lens=spec, rating=rating)


def costs(params: dict, csv_text: str | None) -> dict:
    """Like GET /api/backtest/costs."""
    from strategy.research import cost_sensitivity

    strategy, data, bpy, tail = _run(params, csv_text)
    out = cost_sensitivity(strategy, data, bars_per_year=bpy)
    out.update(tail)
    return out


def strategies() -> dict:
    """Like GET /api/strategies, with the dataclasses' defaults (in the browser there is no config)."""
    return strategies_response(None)


# Technical consensus: only the daily, from the snapshot or the mock series.
RATING_DAILY_PERIOD = "2y"            # = strategy.rating.TIMEFRAME_PERIODS["1d"] (a test checks it)


def rating(params: dict, csv_text: str | None, now=None, fetched_at=None) -> dict:
    """
    Like GET /api/rating. Without a server there are only the daily candles (published snapshot or
    mock series, like the backtest): 15m and 1h stay `available: false` with the reason. A candle votes
    if it is closed both at `now` (UTC without time zone; default: now) and at `fetched_at`, the snapshot's
    time (`updated_at` of data/index.json, ISO with time zone, or seconds since 1970): without it, the last
    candle stays open, as in the bot. For the same `fetched_at` the response is the API's.
    """
    symbol, timeframes = parse_rating_query(params.get("symbol"), params.get("timeframes"), DEFAULT_SYMBOL)
    frames = {}
    for tf in timeframes:
        if tf == "1d":
            data, source = load_data(symbol, RATING_DAILY_PERIOD, csv_text, "1d")
            frames[tf] = (data, source, RATING_DAILY_PERIOD, fetched_at)
        else:
            frames[tf] = STATIC_INTRADAY_REASON
    if now is None:
        now = pd.Timestamp.now("UTC").tz_localize(None)
    return rating_response(symbol, frames, now)


def snapshot_name(symbol: str) -> str:
    """Name of the snapshot file for a symbol (same as tools/data_snapshot.py)."""
    s = symbol.strip().upper()
    if not re.fullmatch(r"[A-Z0-9^=.\-]{1,20}", s) or ".." in s:
        raise ValueError(f"Invalid symbol: {symbol!r}")
    return s.replace("^", "_") + ".csv"


# ------------------------------------------------- The bot's results
# Without a server: the account and its latest 50 orders come from state/status.json, the days from state/equity.csv.
TRUNCATED_NOTE = "Only the latest 50 orders are published: fees and trade statistics cover those only"
STATIC_FITNESS_REASON = ("{days} of {long_days} days: without a server only the paper account's days count")


def _book(csv_text: str | None, initial_capital: float) -> "fitness.DayBook":
    book = fitness.DayBook(initial_capital)
    for row in parse_equity_csv(csv_text):
        book.add(row)
    return book


def _published(status: dict | None) -> dict:
    """Symbol, account, orders and costs of status.json (a missing part is empty)."""
    status = status or {}
    account = status.get("account") or {}
    params = status.get("params") or {}
    orders = account.get("orders") or []
    symbol = status.get("symbol") or DEFAULT_SYMBOL
    close = (status.get("last_signal") or {}).get("close")
    filled = (account.get("order_counts") or {}).get("filled")
    truncated = filled is not None and filled > len(orders)
    return {"symbol": symbol, "account": account if "equity" in account else None, "orders": orders,
            "fee_bps": params.get("fee_bps", DEFAULT_FEE_BPS),
            "initial_capital": params.get("initial_capital", INITIAL_CAPITAL),
            "last_prices": {symbol: close} if close else {}, "filled": filled,
            "notes": [TRUNCATED_NOTE] if truncated else []}


def bot_fitness(csv_text: str | None, initial_capital: float, today: str) -> dict:
    """Like status["fitness"], from the paper days of equity.csv only (no backtest)."""
    book = _book(csv_text, initial_capital)
    paper = fitness.paper_returns(fitness.daily_rows(book.digests(), today))
    out = fitness.strategy_fitness(paper, [], first_paper_day=book.first_real_day or today)
    reason = (STATIC_FITNESS_REASON.format(**out) if out["state"] == fitness.INSUFFICIENT else None)
    return {**out, "source": "equity.csv", "computed_at": None, "reason": reason, "backtest": None}


def bot_trades(status: dict | None, limit: int = 50, offset: int = 0) -> dict:
    """Like GET /api/trades."""
    p = _published(status)
    trades = trades_from_orders(p["orders"], p["fee_bps"], p["last_prices"])
    return trades_response(symbol=p["symbol"], source="status.json", reserve=False, notes=p["notes"],
                           trades=trades, limit=limit, offset=offset)


def bot_profit(status: dict | None, csv_text: str | None) -> dict:
    """Like GET /api/profit."""
    p = _published(status)
    return profit_response(symbol=p["symbol"], source="status.json", reserve=False, notes=p["notes"],
                           initial_capital=p["initial_capital"], account=p["account"], orders=p["orders"],
                           fee_bps=p["fee_bps"], last_prices=p["last_prices"],
                           digests=_book(csv_text, p["initial_capital"]).digests(), num_trades=p["filled"])


def bot_daily(status: dict | None, csv_text: str | None, days: int, today: str) -> dict:
    """Like GET /api/daily."""
    p = _published(status)
    return daily_response(symbol=p["symbol"], source="equity.csv", reserve=False, notes=p["notes"],
                          digests=_book(csv_text, p["initial_capital"]).digests(), today=today,
                          trades=trades_from_orders(p["orders"], p["fee_bps"]), days=days)
