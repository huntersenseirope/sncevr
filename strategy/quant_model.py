# free signals: https://194-242-56-10.sslip.io/m/gh
"""
strategy/quant_model.py
=======================
Mathematical and trading logic.

Example strategy: **Moving Average Crossover** (long-only).

    SMA_short(t) = mean of the closes over the last `short_window` periods
    SMA_long(t)  = mean of the closes over the last `long_window` periods

    signal(t) = 1  if SMA_short(t) > SMA_long(t)   (uptrend -> long)
              = 0  otherwise                        (flat / in cash)

    Golden cross: signal goes from 0 to 1  -> BUY
    Death cross : signal goes from 1 to 0  -> SELL

The backtest is vectorized with Pandas/NumPy and avoids *look-ahead bias*:
the signal computed on the close of bar t becomes an order executed
at the **open of bar t+1** (position = signal.shift(1), `execution =
"next_open"`). With `execution = "close"` the order is executed at the close of the
signal bar: it is Backtrader's «cheat-on-close», left only for
comparison. Transaction costs are in basis points on every change of
position and fall on the execution bar (see `position_returns`).

To add new strategies just extend `BaseStrategy` and
implement `generate_signals()`: backtest and metrics are reused.
"""

from __future__ import annotations

import copy
import dataclasses
import re
from abc import ABC, abstractmethod
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from typing import Any, ClassVar

import numpy as np
import pandas as pd

from strategy.metrics import (
    DEFAULT_BARS_PER_YEAR,
    effective_bars_per_year,
    round_trip_rows,
    round_trip_stats,
    round_trip_table,
    time_formatter,
    trade_confidence,
)

# Historical value, kept for compatibility: the metrics now use the number
# of bars a year of the market and the interval (see strategy/metrics.py).
TRADING_DAYS_PER_YEAR = DEFAULT_BARS_PER_YEAR

class InsufficientDataError(ValueError):
    """
    Too little data for the strategy to compute the signal («Insufficient data: at least
    N bars needed, received M.»). Subclass of `ValueError`: whoever catches `ValueError` is unaffected; the
    bot tells it apart from a real error and shows it as «insufficient data».
    """


# Order execution rules: at the open of the bar after the signal
# (default) or at the close of the signal bar (for comparison only).
EXECUTIONS = ("next_open", "close")


def check_execution(execution: str) -> str:
    """Validates the execution rule (`ValueError` if it is not in `EXECUTIONS`)."""
    if execution not in EXECUTIONS:
        raise ValueError(f"execution must be one of {list(EXECUTIONS)}, received {execution!r}.")
    return execution


def check_bps(name: str, value: float) -> float:
    """
    Validates a cost in basis points: finite number with 0 <= value < 10000.

    10000 bps is 100%: from there up `1 − cost` is no longer positive and
    the equity would become zero or negative; NaN and infinity would make it NaN.
    """
    if not (np.isfinite(value) and 0 <= value < 10_000):
        raise ValueError(f"{name} must be a finite number between 0 (included) and 10000 (excluded), received {value!r}.")
    return float(value)


def check_position_size(value: float) -> float:
    """
    Validates `position_size_pct`: finite number with 0 < value <= 100.

    It is the share of the cash invested at every BUY, like the bot's `POSITION_SIZE_PCT`.
    0 would mean never investing and above 100 leverage would be needed, which
    the backtest does not model.
    """
    try:
        ok = bool(np.isfinite(value)) and 0 < value <= 100
    except TypeError:
        ok = False
    if not ok:
        raise ValueError(
            f"position_size_pct must be a finite number between 0 (excluded) and 100 (included), received {value!r}."
        )
    return float(value)


# Limits of the exit levels, in % of the executed entry price: (maximum, maximum included).
EXIT_LIMITS = {"stop_loss_pct": (100.0, False), "take_profit_pct": (1000.0, True), "trailing_pct": (100.0, False)}
EXIT_REASONS = ("signal", "stop_loss", "take_profit", "trailing_stop", "trailing_channel")
# Channel trailing: number of bars of the moving minimum, integer in [2, 200]; None = off.
CHANNEL_LIMITS = (2, 200)
# Stop of the bot's protections (`ProtectionRisk`, at the cycle and at the market price), distinct from `stop_loss`
# (the strategy's stop, inside the candle and at the level): only the event-driven backtest produces it, which counts the
# reasons on `EVENT_EXIT_REASONS`. The vectorized one stays on `EXIT_REASONS`.
RISK_STOP_REASON = "risk_stop_loss"
EVENT_EXIT_REASONS = EXIT_REASONS + (RISK_STOP_REASON,)
# Day limits: they enter the event-driven backtest's `exit_reasons` only with the limits on,
# so the metrics without limits stay as before (`EVENT_EXIT_REASONS` does not change).
RISK_DAILY_REASONS = ("risk_daily_loss", "risk_daily_profit")


def check_exit_level(name: str, value: float | None) -> float | None:
    """
    Validates an exit level (`stop_loss_pct`, `take_profit_pct`, `trailing_pct`).

    None = off. Otherwise a finite number with 0 < value < 100 (stop and
    trailing: at 100% the stop would be at price zero) or 0 < value <= 1000 (target).
    """
    if value is None:
        return None
    hi, inclusive = EXIT_LIMITS[name]
    try:
        ok = bool(np.isfinite(value)) and value > 0 and (value <= hi if inclusive else value < hi)
    except TypeError:
        ok = False
    if not ok:
        bound = f"{hi:g} (included)" if inclusive else f"{hi:g} (excluded)"
        raise ValueError(f"{name} must be None or a finite number between 0 (excluded) and {bound}, received {value!r}.")
    return float(value)


def check_channel_bars(value) -> int | None:
    """
    Validates `trailing_channel_bars`: None = off, otherwise an integer (not bool, `np.integer` too) between 2 and 200.
    """
    if value is None:
        return None
    lo, hi = CHANNEL_LIMITS
    if isinstance(value, (bool, np.bool_)) or not isinstance(value, (int, np.integer)) or not lo <= value <= hi:
        raise ValueError(f"trailing_channel_bars must be None or an integer between {lo} and {hi}, received {value!r}.")
    return int(value)


def exit_levels(params) -> dict:
    """
    The active exit levels of the parameters (empty if all are off). The channel trailing
    (`trailing_channel_bars`, a number of bars and not a percentage) is there only if set: it is the only source
    of the «active exits» for grids, backtest, windows and bot.
    """
    out = {k: float(getattr(params, k)) for k in EXIT_LIMITS if getattr(params, k, None) is not None}
    bars = getattr(params, "trailing_channel_bars", None)
    if bars is not None:
        out["trailing_channel_bars"] = int(bars)
    return out


def exit_reason_keys(reasons: tuple, levels: dict) -> tuple:
    """The exit reasons to count: `trailing_channel` only with the channel on (the earlier JSON when off)."""
    return tuple(r for r in reasons if r != "trailing_channel" or "trailing_channel_bars" in levels)


def resolve_position_size(requested: float | None, bot_default: float) -> float:
    """
    Share of the cash for a backtest requested by the API or the serverless site.

    If the request gives it, that one applies (validated). Otherwise the bot's
    applies, limited to [0, 100] as `core.engine._buy_quantity` does; if the bot
    does not invest (0) there is no default backtest and it must be given: `ValueError`.
    """
    if requested is not None:
        return check_position_size(requested)
    pct = min(max(float(bot_default), 0.0), 100.0)
    if pct == 0:
        raise ValueError("the bot does not invest: set position_size_pct")
    return check_position_size(pct)


def start_position(index: pd.Index, start) -> int:
    """
    Position of the first bar with index >= `start` (0 if `start` is None).

    `ValueError` if `start` is not a date or cannot be compared with the index
    (for example it has a time zone and the index does not, or vice versa).
    """
    if start is None:
        return 0
    try:
        return int(index.searchsorted(pd.Timestamp(start)))
    except (TypeError, ValueError) as exc:
        raise ValueError(
            f"start not comparable with the data dates: {start!r} (index with time zone "
                        f"{getattr(index, 'tz', None)}). Use a date with the same time zone as the index."
        ) from exc


# ============================================================== Parameters
@dataclass
class StrategyParams:
    short_window: int = 20
    long_window: int = 50
    initial_capital: float = 10_000.0
    fee_bps: float = 5.0            # cost per trade in basis points (5 bps = 0.05%)
    risk_free_rate: float = 0.0     # annual risk-free rate for the Sharpe ratio
    execution: str = "next_open"    # "next_open" (open of the bar after the signal) or "close"
    slippage_bps: float = 0.0       # slippage on the execution price, against you (recommended 5)
    position_size_pct: float = 100.0  # share of the cash invested at every BUY (like the bot's POSITION_SIZE_PCT)
    # Protective exits, in % of the executed entry price (None = off). The bot applies them only if set
    # (STOP_LOSS_PCT, TAKE_PROFIT_PCT, TRAILING_PCT; core.pipeline.StrategyExits, rule of the event-driven close backtest).
    stop_loss_pct: float | None = None
    take_profit_pct: float | None = None
    trailing_pct: float | None = None
    # Channel trailing: stop at the minimum of the last N bars, which rises and does not fall (None = off).
    trailing_channel_bars: int | None = None
    # 1d technical consensus filter on new BUYs: "off", "not_sell" or "buy", like the bot's RATING_FILTER.
    rating_filter: str = "off"

    def __post_init__(self) -> None:
        if self.short_window < 1 or self.long_window < 2:
            raise ValueError("The moving-average windows must be positive.")
        if self.short_window >= self.long_window:
            raise ValueError("short_window must be strictly smaller than long_window.")
        if self.initial_capital <= 0:
            raise ValueError("initial_capital must be > 0.")
        check_bps("fee_bps", self.fee_bps)
        check_bps("slippage_bps", self.slippage_bps)
        check_execution(self.execution)
        check_position_size(self.position_size_pct)
        for name in EXIT_LIMITS:
            check_exit_level(name, getattr(self, name))
        check_channel_bars(self.trailing_channel_bars)
        self.rating_filter = check_rating_filter(self.rating_filter)


@dataclass
class BacktestResult:
    metrics: dict
    equity_curve: pd.Series = field(repr=False)
    trades: pd.DataFrame = field(repr=False)
    signals: pd.DataFrame = field(repr=False)
    # Buy & Hold over the same period, capital and execution rule as the strategy.
    benchmark_curve: pd.Series | None = field(default=None, repr=False)
    # Trade table (`metrics.round_trip_table`): net of commissions, the open one included.
    round_trips: pd.DataFrame | None = field(default=None, repr=False)
    # Indicator warm-up (`BaseStrategy.warmup_report`); None if built by hand.
    warmup: dict | None = field(default=None, repr=False)

    def to_dict(self, tail: int | None = None) -> dict:
        """
        JSON-friendly serialization (for the APIs).

        Every point of the curve also includes the Buy & Hold benchmark
        (`benchmark_curve`: same start as the strategy, entry commission
        included) and the `in_market` flag (position held on the
        bar): when it is 0 the strategy is in cash and the equity stays
        flat, which the dashboard highlights. The curve starts from the first
        evaluated bar: there is no indicator warm-up.

        `trades` lists the single executions (BUY and SELL); `round_trips` the
        complete trades with net return, PnL, commissions, MAE/MFE and
        `status` ("closed" or "open" for the one still open at the end of the period) and
        `exit_reason` (`signal`, `stop_loss`, `take_profit`, `trailing_stop`;
        None for the open trade). With an exit on the entry bar and
        `next_open` BUY and SELL have the same date (BUY first); with `close`
        the BUY has the date of the previous bar (the signal's, at whose close
        it buys) and the SELL that of the bar where the exit happens.
        Dates are `YYYY-MM-DD` with daily data and `isoformat()` (date and
        time) with intraday data, where the date alone would be the same for all the
        bars of a day.

        `warmup` is the indicator warm-up (`BaseStrategy.warmup_report`,
        Python types only), the same in the event-driven backtest.

        To the metrics are added here the 95% intervals of expectancy and
        win rate, `expectancy_ci95_pct` and `win_rate_ci95_pct`, if they are not
        already there: `backtest` computes them only with `confidence=True`, to avoid paying
        for the bootstrap at every backtest of a grid.
        """
        eq = self.equity_curve if tail is None else self.equity_curve.tail(tail)
        n = len(eq)
        # Benchmark and position aligned to the curve by position (the curve is the tail of the series):
        # it also works with duplicate dates in the index.
        benchmark = self.benchmark_curve
        if benchmark is None:                      # hand-built result, without benchmark
            close = self.signals["close"].iloc[-len(self.equity_curve):]
            benchmark = self.metrics["initial_capital"] * close / close.iloc[0]
        bench = benchmark.to_numpy()[len(benchmark) - n:]
        in_market = self.signals["in_market"].to_numpy()[len(self.signals) - n:]
        fmt = time_formatter(self.signals.index)   # date only if daily, date and time if intraday
        closed = (
            self.round_trips.loc[self.round_trips["status"] == "closed", "net_pct"].tolist()
            if self.round_trips is not None and "expectancy_ci95_pct" not in self.metrics else []
        )
        metrics = self.metrics if "expectancy_ci95_pct" in self.metrics else {**self.metrics, **trade_confidence(closed)}
        return {
            "metrics": metrics,
            "equity_curve": [
                {
                    "date": fmt(d),
                    "equity": round(float(v), 2),
                    "benchmark": round(float(bench[i]), 2),
                    "in_market": int(in_market[i]),
                }
                for i, (d, v) in enumerate(eq.items())
            ],
            "trades": [
                {
                    "date": fmt(d),
                    "side": row["side"],
                    "price": round(float(row["price"]), 4),
                }
                for d, row in self.trades.iterrows()
            ],
            "round_trips": self._round_trips_json(fmt),
            "warmup": copy.deepcopy(self.warmup),
        }

    def _round_trips_json(self, fmt) -> list[dict]:
        """Trade table for the JSON: dates written with `fmt`, numbers rounded, empty = None."""
        if self.round_trips is None:
            return []
        digits = {"entry_price": 4, "exit_price": 4, "gross_pct": 4, "net_pct": 4, "pnl": 2, "fees": 2,
                  "quantity": 6, "mae_pct": 4, "mfe_pct": 4}
        out = []
        for row in self.round_trips.to_dict("records"):
            item = {}
            for key, value in row.items():
                if key in ("entry_time", "exit_time"):
                    item[key] = fmt(value) if pd.notna(value) else None
                elif key in ("status", "exit_reason"):
                    item[key] = value if isinstance(value, str) else None
                elif pd.isna(value):
                    item[key] = None
                elif key == "bars":
                    item[key] = int(value)
                else:
                    item[key] = round(float(value), digits[key])
            out.append(item)
        return out


# ============================================================== Strategy registry
# Strategies chosen by name (API, site, studies, bot). The idea of registering
# with `__init_subclass__` is from pyrobosim (MIT), the code is ours. Only a subclass of `BaseStrategy` is registered
# that declares `params_class` in its own body (explicit opt-in): the tests' trial classes are not.
# Defined before `BaseStrategy` because this module's strategies register while it loads.
@dataclass(frozen=True)
class ParamSpec:
    """
    Specific parameter of a strategy, as the API, site and page read it: name of the dataclass
    field, label, type (`"int"`, `"float"` or `"choice"`) and limits `lo`–`hi` (included, except
    `lo_open`/`hi_open`); a `"choice"` is a text among `choices` and has no limits.
    """

    name: str
    label: str
    kind: str
    lo: float = 0
    hi: float = 0
    lo_open: bool = False
    hi_open: bool = False
    choices: tuple[str, ...] = ()

    def check(self, value):
        """
        `value` (already int or float) if within the limits, otherwise ValueError with STRATEGY_RANGE_TEXT;
        for a choice, the text if it is one of `choices`, otherwise ValueError with STRATEGY_OPTION_TEXT.
        """
        if self.kind == "choice":
            if not isinstance(value, str) or value not in self.choices:
                raise ValueError(STRATEGY_OPTION_TEXT.format(field=self.name, choices=list(self.choices),
                                                             received=_received(value)))
            return value
        ok = ((value > self.lo if self.lo_open else value >= self.lo)
              and (value < self.hi if self.hi_open else value <= self.hi))
        if not ok:                                   # NaN included: every comparison is false
            try:
                shown = format(value, "g")
            except (OverflowError, TypeError, ValueError):   # huge integer (JSON of STRATEGY_PARAMS)
                shown = _received(str(value))
            text = STRATEGY_RANGE_TEXT.replace("{value:g}", "{value}")
            raise ValueError(text.format(
                field=self.name, lo=self.lo, hi=self.hi, value=shown,
                lo_side="excluded" if self.lo_open else "included", hi_side="excluded" if self.hi_open else "included"))
        return value


# Technical consensus filter in the backtest: same rule and same text as `config.Settings.rating_filter`.
RATING_FILTER_MODES = ("off", "not_sell", "buy")
RATING_FILTER_TEXT = "{name} must be off, not_sell or buy (empty = off), received {raw!r}"
RATING_ECHO_CHARS = 40       # received value repeated in the error: cut with «…» (like the lens)
RATING_DAILY_MISSING = "With rating_filter on, daily candles (rating_daily) are required."


def check_rating_filter(raw, name: str = "rating_filter") -> str:
    """Filter mode: spaces and capitals tolerated, empty = off; an unknown value is an error (shows `raw`)."""
    mode = (raw.strip().lower() or "off") if isinstance(raw, str) else raw
    if mode not in RATING_FILTER_MODES:
        shown = raw[:RATING_ECHO_CHARS] + "…" if isinstance(raw, str) and len(raw) > RATING_ECHO_CHARS else raw
        raise ValueError(RATING_FILTER_TEXT.format(name=name, raw=shown))
    return mode


def rating_gate(want: np.ndarray, allowed: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """
    Consensus filter on the wanted position `want` (signal of the bar before). A BUY, i.e. `want[i] > 0` with
    `out[i-1] == 0`, passes only if `allowed[i]`; denied it stays 0 (`skipped[i]`) and is retried at every bar after as long as
    `want` stays at 1. Whoever is already in stays in and sales do not consult the filter. Returns `(out, skipped)`.
    """
    want = np.asarray(want, dtype=float)
    out = want.copy()
    skipped = np.zeros(len(want), dtype=bool)
    for i in range(len(want)):
        if want[i] > 0 and (i == 0 or out[i - 1] == 0) and not allowed[i]:
            out[i] = 0.0
            skipped[i] = True
    return out, skipped


# Fields common to every parameter dataclass (capital, costs, execution, share, exits): they have their
# parameters in the API and the bot. The other fields are «specific» and must be described by `param_specs`.
COMMON_PARAM_FIELDS = ("initial_capital", "fee_bps", "risk_free_rate", "execution", "slippage_bps",
                       "position_size_pct", "stop_loss_pct", "take_profit_pct", "trailing_pct",
                       "trailing_channel_bars", "rating_filter")
DEFAULT_STRATEGY = "moving_average_crossover"
STRATEGY_CHOICE_TEXT = "strategy must be one of {choices}, received {received}"
STRATEGY_FIELDS_TEXT = "unknown parameters for {strategy}: {unknown}; allowed: {allowed}"
STRATEGY_INT_TEXT = "{field} must be an integer, received {raw!r}"
STRATEGY_NUMBER_TEXT = "{field} must be a number"
STRATEGY_OPTION_TEXT = "{field} must be one of {choices}, received {received}"
STRATEGY_RANGE_TEXT = "{field} must be between {lo:g} ({lo_side}) and {hi:g} ({hi_side}), received {value:g}"
_STRATEGY_NAME = re.compile(r"[a-z][a-z0-9_]{1,39}")
_REGISTRY: dict[str, type] = {}


def _register(cls: type) -> None:
    """
    Registers `cls` under `cls.name`. TypeError (at import) if the name is not valid, if `params_class` is not
    a dataclass with all the common fields or if `param_specs` does not describe, in the same order, its specific
    fields. A name already taken by another class is a TypeError, and so is a `params_class` already used by
    another class (`strategy_from_params` chooses from the type of the parameters); the same `module.qualname`
    (module reload) replaces the registered class.
    """
    name = cls.__dict__.get("name", getattr(cls, "name", None))
    where = f"{cls.__module__}.{cls.__qualname__}"
    if not isinstance(name, str) or not _STRATEGY_NAME.fullmatch(name):
        raise TypeError(f"{where}: invalid strategy name {name!r} (needs [a-z][a-z0-9_]{{1,39}})")
    pc = cls.params_class
    if not (isinstance(pc, type) and dataclasses.is_dataclass(pc)):
        raise TypeError(f"{where}: params_class must be a dataclass, received {pc!r}")
    names = [f.name for f in dataclasses.fields(pc)]
    missing = [n for n in COMMON_PARAM_FIELDS if n not in names]
    if missing:
        raise TypeError(f"{where}: {pc.__name__} is missing the common fields {missing}")
    specific = [n for n in names if n not in COMMON_PARAM_FIELDS]
    specs = tuple(cls.param_specs)
    if [s.name for s in specs] != specific or any(
            s.kind not in ("int", "float", "choice")
            # The page's limits (cleanCatalog): otherwise it would silently drop the whole strategy.
            or (s.kind == "choice" and not (0 < len(s.choices or ()) <= 20 and all(
                isinstance(c, str) and _STRATEGY_NAME.fullmatch(c) for c in s.choices)))
            for s in specs):
        raise TypeError(f"{where}: param_specs must describe, in the same order, the fields {specific} of "
                        f"{pc.__name__} (type int, float or choice with 1 to 20 choices written like a strategy name), received "
                        f"{[s.name for s in specs]}")
    old = _REGISTRY.get(name)
    if old is not None and f"{old.__module__}.{old.__qualname__}" != where:
        raise TypeError(f"strategy {name!r} already registered by {old.__module__}.{old.__qualname__}")
    # `strategy_from_params` chooses the strategy from the type of the parameters: two strategies with the same dataclass
    # would make the second run like the first, without warnings.
    for other_name, other in _REGISTRY.items():
        other_where = f"{other.__module__}.{other.__qualname__}"
        if other.params_class is pc and other_where != where:
            raise TypeError(f"{where}: {pc.__name__} is already the parameters dataclass of {other_where} "
                                                        f"({other_name!r}): each strategy has its own parameters dataclass")
    _REGISTRY[name] = cls


# ============================================================== Strategies
class BaseStrategy(ABC):
    """Interface common to all the strategies."""

    name: str = "base"
    # Registry: label and description for /api/strategies, dataclass of the parameters and
    # specific parameters. Declaring `params_class` in the class body registers it (`_register`).
    label: ClassVar[str] = ""
    description: ClassVar[str] = ""
    params_class: ClassVar[type | None] = None
    param_specs: ClassVar[tuple[ParamSpec, ...]] = ()
    # Columns of `generate_signals` that are indicators, for `warmup_report`. None = all the numeric columns
    # added to the data, except `signal`, `position` and `in_market`: whoever adds other columns must declare it.
    indicator_columns: tuple[str, ...] | None = None

    def __init_subclass__(cls, **kwargs) -> None:
        super().__init_subclass__(**kwargs)
        if "params_class" in cls.__dict__:      # explicit opt-in: the tests' subclasses do not register
            _register(cls)

    def __init__(self, params: StrategyParams | None = None) -> None:
        self.params = params or StrategyParams()

    @abstractmethod
    def generate_signals(self, data: pd.DataFrame) -> pd.DataFrame:
        """
        Must return a copy of `data` with at least the columns:
            signal   -> desired position (0 = flat, 1 = long)
            position -> change in signal (+1 = BUY, -1 = SELL, 0 = hold)
        """

    def warmup_bars(self) -> int:
        """
        Initial bars where the indicators are not yet defined and the
        strategy cannot have a signal. The backtest does not evaluate them: equity,
        metrics and Buy & Hold start from the bar with this index.
        """
        return 0

    def warmup_report(self, data: pd.DataFrame, signals: pd.DataFrame | None = None) -> dict:
        """
        Indicator warm-up on the data received, Python types only:

            {"indicators": {name: {"nan_bars", "first_valid", "first_valid_time"}}, "ready_bar"}

        `nan_bars` = bars with the indicator NaN over the whole series, `first_valid` = position of the
        first bar with the indicator defined and `first_valid_time` its date, written like the curve's
        dates (`metrics.time_formatter`); None if the indicator is never defined.
        `ready_bar` = first bar with all the indicators defined (0 without indicators, None if never):
        for the strategies in `strategy/` it is `warmup_bars()` (`tests/test_warmup.py`).

        The indicators are `indicator_columns` or, if None, the numeric columns that
        `generate_signals` adds to the data, except `signal`, `position` and `in_market`. A
        strategy that adds columns that are not indicators (strengths, scores, values already
        filled with 0) must declare `indicator_columns`; a name missing from the output of
        `generate_signals` is a `ValueError`. On clean data `ready_bar` = `warmup_bars()`; with NaN
        in the data after the warm-up `nan_bars` exceeds the indicator's `first_valid`. `signals`
        (optional) is the already computed output of `generate_signals(data)`. It uses only the bars
        received: the report on `data[:t+1]` is that of the whole series restricted to those bars.
        """
        sig = self.generate_signals(data) if signals is None else signals
        if self.indicator_columns is not None:
            absent = [c for c in self.indicator_columns if c not in sig.columns]
            if absent:
                raise ValueError(f"{type(self).__name__}.indicator_columns: columns absent in generate_signals {absent}.")
            cols = list(self.indicator_columns)
        else:
            cols = [c for c in sig.columns
                    if c not in data.columns and c not in ("signal", "position", "in_market")
                    and pd.api.types.is_numeric_dtype(sig[c]) and not pd.api.types.is_bool_dtype(sig[c])]
        index = sig.index
        fmt = time_formatter(index) if isinstance(index, pd.DatetimeIndex) else str
        indicators = {}
        for c in cols:
            valid = sig[c].notna().to_numpy()
            first = int(np.argmax(valid)) if valid.any() else None
            indicators[str(c)] = {
                "nan_bars": int((~valid).sum()),
                "first_valid": first,
                "first_valid_time": None if first is None else str(fmt(index[first])),
            }
        ready = sig[cols].notna().all(axis=1).to_numpy() if cols else np.ones(len(sig), dtype=bool)
        return {"indicators": indicators, "ready_bar": int(np.argmax(ready)) if ready.any() else None}

    # -------------------------------------------------------- Live signal
    def latest_signal(self, data: pd.DataFrame) -> dict:
        """Latest available signal, used by the live bot at every cycle."""
        sig = self.generate_signals(data)
        last = sig.iloc[-1]
        action = {1: "BUY", -1: "SELL"}.get(int(last["position"]), "HOLD")
        out = {
            "timestamp": sig.index[-1].isoformat(),
            "close": round(float(last["close"]), 4),
            "signal": int(last["signal"]),
            "action": action,
        }
        for col in ("sma_short", "sma_long"):
            if col in sig.columns and pd.notna(last[col]):
                out[col] = round(float(last[col]), 4)
        return out

    # ----------------------------------------------------------- Backtest
    def backtest(
        self,
        data: pd.DataFrame,
        bars_per_year: int | None = None,
        start: str | pd.Timestamp | None = None,
        confidence: bool = False,
        lens: pd.DataFrame | None = None,
        lens_interval=None,
        rating_daily: pd.DataFrame | None = None,
    ) -> BacktestResult:
        """
        Vectorized backtest. `bars_per_year` is the annualization factor
        (e.g. `metrics.bars_per_year("5m", "crypto")`); if missing it is measured
        from the series' dates.

        The signal of bar t is executed on bar t+1, at its open
        (`execution="next_open"`) or at the close of t (`"close"`). A signal that
        changes on the last bar is not executed: it stays in `pending_order`.

        The evaluation starts from bar t0 = the later of the
        warm-up (`warmup_bars()`) and `start` (date: first bar with
        index >= start). The earlier bars serve only the indicators: equity,
        metrics, curve and Buy & Hold start from t0, with no position; the first
        possible order is executed on bar t0+1. Buy & Hold buys on
        t0+1 with the same execution rule, the same commission and the same
        slippage, and does not sell. `slippage_bps` moves every executed
        price against you: purchases at R·(1 + s), sales at R·(1 − s).

        `position_size_pct` (w = share / 100) is the part of the cash invested
        at every BUY, like the bot's `POSITION_SIZE_PCT` (`core.engine._buy_quantity`):
        the rest stays in cash and the position is **not** rebalanced until
        the sale (see `scale_exposure`). The entry commission is
        w·E·c on the cash E; the bot pays it on the notional w·E/(1 + c), i.e.
        w·E·c/(1 + c): the difference is of the order of c² (5 bps -> 0.000025%).
        Buy & Hold stays at 100% of the capital. The bot's fixed quantity
        (`TRADE_QUANTITY`) is not modeled here: the event-driven backtest does it
        (`backtest/event_driven.py`), which uses the same PaperBroker as the bot and whose
        parity with this backtest, apart from the commissions factor, is
        verified in `tests/test_event_driven.py`.

        `stop_loss_pct`, `take_profit_pct` and `trailing_pct` (None = off)
        add protective exits, computed by `position_path`: levels in %
        of the executed entry price, prudent rule if a candle touches
        stop and target, exit at the open if it opens beyond the level, no re-entry
        until the signal goes back to 0. The `high` and `low` columns are needed.
        The bot applies them only if set (`STOP_LOSS_PCT`, `TAKE_PROFIT_PCT`,
        `TRAILING_PCT`), from the candle closed after the purchase one: it is the rule
        of the event-driven backtest with `execution="close"` (`core.pipeline.EXIT_BOT_RULE`).
        Buy & Hold stays without a stop. With active stops the metrics
        also have `exit_reasons` (count of closed trades by reason);
        without them, the key is not there. The keys are those of `EXIT_REASONS` and `trailing_channel` is there only with
        the channel on.

        `trailing_channel_bars` = N (None = off): stop at the minimum of the N previous bars, which rises
        and does not fall (see `position_path`); the minimum is computed on the whole series, from bar 0.

        `rating_filter` ("off" = off) with `rating_daily` (daily candles: the same bars if the backtest
        is daily): a BUY, i.e. the wanted position that goes from 0 to 1 on bar i, passes only if the label
        of the technical consensus of the closed day, in force on i (`strategy.rating.labels_at`), is allowed by the
        mode; denied, it is retried at every bar while the signal stays at 1. Sales, stops and open positions do not
        consult it. Off, the parameter is not read. With the filter on the metrics have
        `rating_skipped_buys`; without it, the key is not there.

        `lens` (optional): finer candles (`high` and `low` columns) that decide
        only the ambiguous bars, where a candle touches stop and target (see
        `position_path`); without it, the prudent rule applies. `lens_interval` is the
        nominal duration of the bars (`"1d"`, `"1h"`…, see `lens_duration`), which
        is needed for the window of the last bar. With the lens the metrics
        have `lens` = `{"used", "ambiguous_bars", "resolved", "unresolved"}`;
        without it, the key is not there and the results are those of before.

        With `confidence=True` the metrics also have `expectancy_ci95_pct` and
        `win_rate_ci95_pct` (bootstrap, see `metrics.trade_confidence`);
        otherwise only `BacktestResult.to_dict()` adds them.
        """
        p = self.params
        execution = check_execution(getattr(p, "execution", "next_open"))
        sig = self.generate_signals(data)
        warmup_info = self.warmup_report(data, sig)
        if execution == "next_open" and "open" not in sig.columns:
            raise ValueError(
                "With execution='next_open' the 'open' column is required; without open use execution='close'."
            )

        # Start of the evaluation: after the warm-up and not before `start`.
        n = len(sig)
        warmup = int(self.warmup_bars())
        first = start_position(sig.index, start)
        t0 = max(warmup, first)
        if t0 >= n:
            raise ValueError(
                f"No bar to evaluate: {n} bars, warm-up {warmup}, requested start {start!r}."
            )

        # Position actually held: signal of the bar before (no look-ahead),
        # no position up to and including t0.
        held_all = sig["signal"].shift(1).fillna(0.0).astype(float)
        held_all.iloc[: t0 + 1] = 0.0
        rating_skipped = None
        if check_rating_filter(getattr(p, "rating_filter", "off")) != "off":
            if rating_daily is None:
                raise ValueError(RATING_DAILY_MISSING)
            from strategy.rating import rating_allowed   # only when on: when off nothing changes

            gated, skipped = rating_gate(held_all.to_numpy(),
                                         rating_allowed(sig.index, rating_daily, p.rating_filter))
            held_all = pd.Series(gated, index=held_all.index)
            rating_skipped = int(skipped.sum())

        close = sig["close"].iloc[t0:]
        open_ = sig["open"].iloc[t0:] if "open" in sig.columns else None
        high = sig["high"].iloc[t0:] if "high" in sig.columns else None
        low = sig["low"].iloc[t0:] if "low" in sig.columns else None
        slippage = float(getattr(p, "slippage_bps", 0.0))
        levels = exit_levels(p)
        # Channel trailing: the minimum of the last N bars is computed on the whole series, from bar
        # 0, not on the stretch from t0: this way vectorized, events and bot coincide.
        channel_kw = {}
        if "trailing_channel_bars" in levels:
            if high is None or low is None:
                raise ValueError("Stop loss, take profit, trailing stop and channel trailing require the "
                                                                  "columns 'high' and 'low'.")
            _, _, lo_full = exit_bars(sig["close"].to_numpy(dtype=float),
                                      sig["open"].to_numpy(dtype=float) if "open" in sig.columns else None,
                                      sig["high"].to_numpy(dtype=float), sig["low"].to_numpy(dtype=float))
            channel_kw["channel_floor"] = _channel_floor(lo_full, levels["trailing_channel_bars"])[t0:]

        # Returns, position changes and executed price: commission on the execution bar.
        # With active stops the effective position may close before the signal.
        path = position_path(close, open_, held_all.iloc[t0:], p.fee_bps, execution, slippage,
                             high=high, low=low, lens=lens, lens_interval=lens_interval, **levels, **channel_kw)
        strat_ret, held = path.returns, path.held
        held_all.iloc[t0:] = held.to_numpy()
        sig["in_market"] = held_all.astype(int)
        # Share of the cash invested at every BUY: at 100% (default) nothing is touched.
        exposure = check_position_size(getattr(p, "position_size_pct", 100.0)) / 100
        if exposure != 1.0:
            strat_ret = pd.Series(scale_exposure(strat_ret.to_numpy(), path.entries, exposure), index=strat_ret.index)
        equity = p.initial_capital * (1 + strat_ret).cumprod()
        equity.name = "equity"

        # Buy & Hold over the same period: buys on bar t0+1 as the strategy would.
        bench_held = pd.Series(1.0, index=close.index)
        bench_held.iloc[0] = 0.0
        bench_ret, _, _ = position_returns(close, open_, bench_held, p.fee_bps, execution, slippage)
        benchmark = p.initial_capital * (1 + bench_ret).cumprod()
        benchmark.name = "benchmark"

        trades = path_trades(path, execution)

        # Signal changed on the last bar: pending order, not a trade. A position closed
        # by a stop with the signal still at 1 is not a pending BUY (a new signal is needed).
        diff = int(sig["signal"].iloc[-1]) - int(held.iloc[-1])
        pending = "BUY" if diff > 0 and not path.blocked_at_end else "SELL" if diff < 0 else None

        metrics = compute_metrics(
            strategy_returns=strat_ret,
            asset_returns=bench_ret,
            equity=equity,
            trades=trades,
            initial_capital=p.initial_capital,
            risk_free_rate=p.risk_free_rate,
            bars_per_year=bars_per_year,
            fee_bps=p.fee_bps,
            positions=held,
            confidence=confidence,
        )
        round_trips = round_trip_table(
            trades, equity.index, p.fee_bps, initial_capital=p.initial_capital,
            high=high, low=low, close=close, execution=execution, exposure=exposure,
        )
        if levels:
            closed = round_trips.loc[round_trips["status"] == "closed", "exit_reason"]
            metrics["exit_reasons"] = {r: int((closed == r).sum()) for r in exit_reason_keys(EXIT_REASONS, levels)}
        if path.lens is not None:
            metrics["lens"] = dict(path.lens)
        if rating_skipped is not None:
            metrics["rating_skipped_buys"] = rating_skipped
        metrics["warmup_bars"] = warmup
        metrics["data_start"] = time_formatter(sig.index)(sig.index[0])
        metrics["pending_order"] = pending
        metrics["open_missing_bars"] = (
            int(_reference_price(close.to_numpy(dtype=float), open_.to_numpy(dtype=float), execution)[1].sum())
            if execution == "next_open" else 0
        )
        metrics["strategy"] = self.name
        metrics["params"] = asdict(p)
        return BacktestResult(metrics=metrics, equity_curve=equity, trades=trades, signals=sig,
                              benchmark_curve=benchmark, round_trips=round_trips, warmup=warmup_info)


class MovingAverageCrossover(BaseStrategy):
    """Trend-following strategy based on the crossover of two SMAs."""

    name = "moving_average_crossover"
    label = "Moving-average crossover (SMA)"
    description = ("Long when the short simple moving average is above the long one, otherwise in cash; "
                                      "the signal at a candle's close becomes an order on the next candle.")
    params_class = StrategyParams
    # Same limits as the Queries of /api/backtest.
    param_specs = (ParamSpec("short_window", "Short SMA", "int", 1, 400),
                   ParamSpec("long_window", "Long SMA", "int", 2, 500))

    def warmup_bars(self) -> int:
        """The long SMA is defined from bar `long_window − 1`."""
        return self.params.long_window - 1

    def generate_signals(self, data: pd.DataFrame) -> pd.DataFrame:
        if "close" not in data.columns:
            raise ValueError("The DataFrame must contain the 'close' column.")
        if len(data) < self.params.long_window:
            raise InsufficientDataError(
                f"Insufficient data: need at least {self.params.long_window} bars, "
                                f"received {len(data)}."
            )

        df = data.copy()
        df["sma_short"] = df["close"].rolling(self.params.short_window, min_periods=self.params.short_window).mean()
        df["sma_long"] = df["close"].rolling(self.params.long_window, min_periods=self.params.long_window).mean()

        # Signal valid only when both averages are defined.
        valid = df["sma_long"].notna()
        df["signal"] = np.where(valid & (df["sma_short"] > df["sma_long"]), 1, 0)
        df["position"] = df["signal"].diff().fillna(0).astype(int)
        return df


# ============================================================= Execution
def check_close(close: np.ndarray, index: pd.Index | None = None) -> None:
    """`ValueError` if a close of the evaluated period is not finite or not positive."""
    with np.errstate(invalid="ignore"):
        bad = ~(np.isfinite(close) & (close > 0))
    if bad.any():
        i = int(np.argmax(bad))
        where = f" ({index[i]})" if index is not None else ""
        raise ValueError(
            f"Invalid close price in the evaluated period: {int(bad.sum())} bars with non-finite close or <= 0, "
                        f"the first at position {i}{where}."
        )


def _reference_price(close: np.ndarray, open_: np.ndarray | None, execution: str) -> tuple[np.ndarray, np.ndarray]:
    """
    Reference price R_t of the order executed on bar t and bars without a valid open.

    `next_open`: R_t = open(t); if the open is missing (NaN, infinite or <= 0) it falls back to
    close(t-1). `close`: R_t = close(t-1). On the first bar there is no previous
    close and the bar's own close is used.
    """
    prev_close = np.empty_like(close)
    prev_close[0] = close[0]
    prev_close[1:] = close[:-1]
    if execution == "close":
        return prev_close, np.zeros(close.shape, dtype=bool)
    if open_ is None:
        raise ValueError("With execution='next_open' the open series is required; without open use execution='close'.")
    with np.errstate(invalid="ignore"):
        missing = ~(np.isfinite(open_) & (open_ > 0))   # NaN, infinite or not positive
    return np.where(missing, prev_close, open_), missing


def _returns_core(close: np.ndarray, ref: np.ndarray, held: np.ndarray, fee: float, slip: float):
    """
    Single formula of the backtest, in numpy. `close` and `ref` have one row
    (bars); `held` may have several rows (one per parameter combination).

    With h = held position, Δ_t = h_t − h_{t-1} (h before the series = 0):
        P_t = R_t · (1 + slip · sign(Δ_t))             executed price
        g_t = P_t / C_{t-1} − 1  (0 on the first bar)  from the previous close to the execution
        d_t = C_t / P_t − 1                             from the execution to the close
        r_t = (1 + h_{t-1}·g_t) · (1 + h_t·d_t) · (1 − fee·|Δ_t|) − 1
    """
    prev_held = np.zeros_like(held)
    prev_held[..., 1:] = held[..., :-1]
    delta = held - prev_held
    price = ref * (1 + slip * np.sign(delta))
    prev_close = np.empty_like(close)
    prev_close[0] = close[0]
    prev_close[1:] = close[:-1]
    gap = price / prev_close - 1
    gap[..., 0] = 0.0
    intrabar = close / price - 1
    turnover = np.abs(delta)
    returns = (1 + prev_held * gap) * (1 + held * intrabar) * (1 - fee * turnover) - 1
    return returns, turnover, price


@dataclass
class PositionPath:
    """
    Position path computed by `position_path`.

    `returns`, `turnover` and `price` as in `position_returns`; `held` is the
    effective position at the end of the bar (0 after a protective exit);
    `exit_reason` = {bar position: reason} of the protective exits;
    `same_bar` = {bar position: executed entry price} of the trades
    opened and closed in the same return bar (turnover 2: BUY and then
    SELL, `price` is that of the sale); `blocked_at_end` is true if the
    last bar is out because of a stop while the signal was still at 1.
    `lens` = lens counts (`{"used", "ambiguous_bars", "resolved",
    "unresolved"}`, see `position_path`) if it was passed, otherwise None.
    """

    returns: pd.Series
    turnover: pd.Series
    price: pd.Series
    held: pd.Series
    exit_reason: dict = field(default_factory=dict)
    same_bar: dict = field(default_factory=dict)
    blocked_at_end: bool = False
    lens: dict | None = None

    @property
    def entries(self) -> np.ndarray:
        """Bars with an executed BUY (including those with entry and exit on the same bar)."""
        mask = (self.held.to_numpy() > 0) & (self.turnover.to_numpy() > 0)
        if self.same_bar:
            mask[list(self.same_bar)] = True
        return mask


# Relative tolerance of the lens sub-candle check (maximum <= the bar's maximum, minimum >=
# the bar's minimum): it covers rounding between series at different intervals, not different data.
LENS_TOLERANCE = 1e-6


def channel_floor(low: np.ndarray, bars: int) -> np.ndarray:
    """
    Minimum of the **previous** `bars` bars: floor_t = min(L_{t−N} … L_{t−1}), NaN if t < N.
    Pure function on the lows (already folded back by `exit_bars`): it uses only data up to t−1, so no look-ahead.
    """
    return pd.Series(low).rolling(bars, min_periods=bars).min().shift(1).to_numpy(float)


_channel_floor = channel_floor      # alias: in `position_path` the name `channel_floor` is an argument


def _bar_exit(o, h, l, stop_fixed, trail, target, *, gap: bool, cap: bool, lens_bar=None, peak=None, channel=None):
    """
    Protective exit on **one** bar, a pure function used by the vectorized backtest
    (`_protective_exits`) and by the event-driven one (`backtest/event_driven.py`).

    `o`, `h`, `l`: open (already folded back to the previous close if missing), high and
    low of the bar. `stop_fixed`, `trail`, `target`: start-of-bar levels
    (None = off); the active stop is the highest among fixed, trailing and channel. `gap`:
    check the opening gap (not on the entry bar with `next_open`).
    `cap`: entry bar with `next_open`, stop at min(level, open).
    `lens_bar`: None (no lens) or a function with no arguments that returns
    the bar's sub-candles `(highs, lows)` already checked, or None if
    they are missing, inconsistent or incomplete; it is called only if the bar is ambiguous.
    `peak`: start-of-bar peak of the trailing (None if the trailing is off).
    `channel`: start-of-bar level of the channel trailing (None = off or not yet defined).
    It depends on the lows of the **previous** bars, so it does not change inside the bar: no «new
    peak» rule for the lens (as for the fixed stop).

    Returns `(exit, lens)`: exit = `(reference price X, reason)`
    or None; lens = None if the bar is not ambiguous, otherwise `"resolved"`
    (decided by the sub-candles) or `"unresolved"` (prudent rule: stop).
    Order: opening gap (open beyond the stop or the target: at the open); then,
    if the low touches the stop and the high the target (ambiguous bar), the lens
    or the stop; then stop; then target.

    With the lens the first sub-candle that touches **only one** level decides. These do not
    decide, and the prudent rule applies, counted as `"unresolved"`: a
    sub-candle that touches both levels (the order inside is unknown); with the
    trailing, a sub-candle before the deciding one with the high
    above the start-of-bar peak (the peak would rise and the trailing with it: the
    rule stays per bar, peak from the highs of the previous bars, and it does not
    change only on the ambiguous bars).
    """
    level, why = stop_fixed, "stop_loss"
    # Dynamic stops in order of precedence on ties (the first wins): fixed, then trailing %, then channel.
    # Future features are added here.
    for value, reason in ((trail, "trailing_stop"), (channel, "trailing_channel")):
        if value is not None and (level is None or value > level):
            level, why = value, reason
    if gap:
        if level is not None and o <= level:
            return (o, why), None
        if target is not None and o >= target:
            return (o, "take_profit"), None
    stop_hit = level is not None and l <= level
    if stop_hit:
        # Entry bar with `next_open`: if slippage exceeds sl/(1 − sl) (i.e. sl < s/(1 + s)) the level
        # P_in(1 − sl) = O(1 + s)(1 − sl) exceeds the open (and maybe the high), a price never traded: it exits
        # at the open, as `close` does, where the opening gap is already checked.
        stop = (min(level, o) if cap else level, why)
        if target is not None and h >= target:          # ambiguous bar: stop and target in the same candle
            sub = lens_bar() if lens_bar is not None else None
            if sub is not None:
                for sub_high, sub_low in zip(*sub):
                    touch_stop, touch_target = sub_low <= level, sub_high >= target
                    if touch_stop and touch_target:     # touches both: the lens does not decide
                        break
                    if touch_stop:
                        return stop, "resolved"
                    if touch_target:
                        return (target, "take_profit"), "resolved"
                    if peak is not None and sub_high > peak:
                        break                           # new peak before the decision: the lens does not decide
            return stop, "unresolved"
        return stop, None
    if target is not None and h >= target:
        return (target, "take_profit"), None
    return None, None


def check_lens(lens) -> pd.DataFrame:
    """
    Validates the lens: DataFrame with `high` and `low` columns and an index in ascending
    order (`ValueError` otherwise). Rows with missing values stay:
    they make the bar they fall in inconsistent.
    """
    if not isinstance(lens, pd.DataFrame):
        raise ValueError(f"lens must be a DataFrame with 'high' and 'low' columns, received {type(lens).__name__}.")
    missing = [c for c in ("high", "low") if c not in lens.columns]
    if missing:
        raise ValueError(f"lens must have the columns 'high' and 'low' (missing {missing}).")
    if not lens.index.is_monotonic_increasing:
        raise ValueError("lens must have an increasing index (sub-candles in time order).")
    return lens


# Calendar durations of candles from one day up (they respect daylight saving with time-zone indexes).
_CALENDAR_INTERVALS = {"1d": pd.DateOffset(days=1), "5d": pd.DateOffset(days=5), "1wk": pd.DateOffset(weeks=1),
                       "1mo": pd.DateOffset(months=1), "3mo": pd.DateOffset(months=3)}


def lens_duration(interval):
    """
    Nominal duration of a bar for the lens window: None, a Yahoo interval
    (`"5m"`, `"1h"`, `"1d"`, `"1wk"`, `"1mo"`…), a positive `pd.Timedelta`
    or a `pd.DateOffset`. From one day up it is calendar-based
    (`DateOffset`: March 31 with daylight saving lasts 23 hours, a month 28–31
    days); intraday it is `utils.data_fetcher.interval_timedelta`. `ValueError`
    for other values.
    """
    if interval is None or isinstance(interval, pd.DateOffset):
        return interval
    if isinstance(interval, pd.Timedelta):
        if interval <= pd.Timedelta(0):
            raise ValueError(f"lens_interval must be a positive duration, received {interval!r}.")
        return interval
    if isinstance(interval, str):
        if interval in _CALENDAR_INTERVALS:
            return _CALENDAR_INTERVALS[interval]
        # Local import: no import cycle at module level.
        from utils.data_fetcher import _INTERVAL_MINUTES, interval_timedelta
        if interval in _INTERVAL_MINUTES:
            return interval_timedelta(interval)
    raise ValueError(
        f"lens_interval must be None, an interval (5m, 1h, 1d, 1wk, 1mo…), a positive pd.Timedelta or a "
                f"pd.DateOffset, received {interval!r}."
    )


def _lens_reader(index: pd.Index, lens: pd.DataFrame, hi: np.ndarray, lo: np.ndarray, duration=None):
    """
    `bar(t)` -> function with no arguments for `_bar_exit`: sub-candles of bar t
    `(highs, lows)` or None if they are missing, inconsistent or incomplete.

    Window of bar t: [start of t, end of t), with end = start of t+1, or
    start of t + `duration` if that is closer (`lens_duration`, the declared nominal
    duration). Without a duration the last bar has no window (lens not used, the
    bar stays `unresolved`); with the duration a bar's window depends
    neither on the bars after nor on the start of the evaluation. Never those of the bar
    t+1. Limits: with sessions straddling midnight (futures, some currency pairs)
    or off-hours data in the lens, the sub-candles in the window are not the
    bar's session: they fall outside the extremes (inconsistent) or do not reproduce
    them (incomplete), and the prudent rule applies.

    Check: at least one sub-candle, no missing value, high >= low
    in every sub-candle; high <= the bar's high and low >= the bar's
    low (consistent) and high >= the bar's high and low <= the bar's
    low (complete: the lens must show both touches, otherwise the missing
    data would make the level that is visible win), all with relative
    tolerance `LENS_TOLERANCE`.
    """
    check_lens(lens)
    idx = pd.Index(index)
    sub_index = lens.index
    sub_high = lens["high"].to_numpy(dtype=float)
    sub_low = lens["low"].to_numpy(dtype=float)
    try:
        sub_index.searchsorted(idx[:1])
    except (TypeError, ValueError) as exc:
        raise ValueError(
            f"lens not comparable with the bar dates (lens time zone {getattr(sub_index, 'tz', None)},"
                        f" bars {getattr(idx, 'tz', None)}): use the same time zone."
        ) from exc
    tol = LENS_TOLERANCE

    def bar(t: int):
        def read():
            start = idx[t]
            end = start + duration if duration is not None else None
            if t + 1 < len(idx) and (end is None or idx[t + 1] < end):
                end = idx[t + 1]
            if end is None:                              # last bar without a declared duration
                return None
            a = int(sub_index.searchsorted(start, side="left"))
            b = int(sub_index.searchsorted(end, side="left"))
            if b <= a:
                return None
            hs, ls = sub_high[a:b], sub_low[a:b]
            if not (np.isfinite(hs).all() and np.isfinite(ls).all()) or (hs < ls).any():
                return None
            top, bottom = hs.max(), ls.min()
            if top > hi[t] * (1 + tol) or bottom < lo[t] * (1 - tol):          # inconsistent
                return None
            if top < hi[t] * (1 - tol) or bottom > lo[t] * (1 + tol):          # incomplete
                return None
            return hs, ls
        return read

    return bar


def exit_bars(c: np.ndarray, o: np.ndarray | None, high: np.ndarray, low: np.ndarray):
    """
    Open, high and low used by the protective exits (also by the event-driven backtest):
    missing open (NaN, infinite or <= 0) or absent = previous close (on the first bar the
    close itself), missing high and low (NaN) = max(O, C) and min(O, C).
    """
    prev_close = np.concatenate((c[:1], c[:-1]))
    if o is None:
        opens = prev_close
    else:
        with np.errstate(invalid="ignore"):
            opens = np.where(np.isfinite(o) & (o > 0), o, prev_close)
    hi = np.where(np.isnan(high), np.maximum(opens, c), high)
    lo = np.where(np.isnan(low), np.minimum(opens, c), low)
    return opens, hi, lo


def _protective_exits(c, o, h, l, ref, held, execution, slip, sl, tp, tr, lens_bar=None, ch_floor=None):
    """
    Protective exits: ({bar: (reference price X, reason)}, lens
    counts). Loop only over the stretches in position, stopping at the first touch of each
    stretch; a bar's rule is `_bar_exit`.

    Entry P_in = R_a·(1 + s) on bar a. SL = P_in(1 − sl), TP = P_in(1 + tp),
    peak_t = max(P_in, H_a … H_{t−1}) (the high of bar t enters from t+1),
    TR_t = peak_t(1 − tr), L_t = max of the active stops. For every bar, in order:
    opening gap (O ≤ L or O ≥ TP: exit at the open; not on the entry bar
    with `next_open`, which opens with the order), low ≤ L (at the stop, even if the
    high touches the target: prudent rule, except the `lens_bar` lens; on the
    entry bar with `next_open` at min(L, O), because if s > sl/(1 − sl) L
    exceeds the open), high ≥ TP (at the target).

    Channel (`ch_floor` = `channel_floor` on the whole series, None = off): per trade, at every bar
    t with finite floor_t the level is max(level_{t−1}, floor_t) (the first is floor_a); it is reset at every entry
    and is part of the active stops with the same «the highest wins» comparison.
    """
    n = len(c)
    out = {}
    stats = {"ambiguous_bars": 0, "resolved": 0, "unresolved": 0}
    prev = np.concatenate(([0.0], held[:-1]))
    starts = np.flatnonzero((held > 0) & (prev == 0))
    for a in starts:
        p_in = ref[a] * (1 + slip)
        stop_fixed = p_in * (1 - sl) if sl is not None else None
        target = p_in * (1 + tp) if tp is not None else None
        peak = p_in
        chan = None
        t = a
        while t < n and held[t] > 0:
            trail = peak * (1 - tr) if tr is not None else None
            if ch_floor is not None and np.isfinite(ch_floor[t]):
                chan = ch_floor[t] if chan is None else max(chan, ch_floor[t])
            entry_next_open = t == a and execution == "next_open"
            hit, lens_state = _bar_exit(o[t], h[t], l[t], stop_fixed, trail, target, gap=not entry_next_open,
                                        cap=entry_next_open, lens_bar=lens_bar(t) if lens_bar is not None else None,
                                        peak=peak if tr is not None else None, channel=chan)
            if lens_state is not None:
                stats["ambiguous_bars"] += 1
                stats[lens_state] += 1
            if hit is not None:
                out[t] = hit
                break
            peak = max(peak, h[t])
            t += 1
    return out, stats


def position_path(
    close: pd.Series,
    open_: pd.Series | None,
    held: pd.Series,
    fee_bps: float,
    execution: str = "next_open",
    slippage_bps: float = 0.0,
    *,
    high: pd.Series | None = None,
    low: pd.Series | None = None,
    stop_loss_pct: float | None = None,
    take_profit_pct: float | None = None,
    trailing_pct: float | None = None,
    trailing_channel_bars: int | None = None,
    channel_floor: np.ndarray | pd.Series | None = None,
    lens: pd.DataFrame | None = None,
    lens_interval=None,
) -> PositionPath:
    """
    Single source of returns, costs, prices and effective position of the backtest.

    `held` is the position wanted by the signal (h_t = signal of t-1). Without
    stops (all None) the result is that of `_returns_core`, the formula of
    `position_returns`, and no protective-exit code is executed.

    With active stops (`high` and `low` are needed, otherwise `ValueError`):
    * percentages are measured from the executed entry price P_in = R_a·(1 + s);
    * trailing: peak = max(P_in, highs of the trade's **previous** bars), no
      look-ahead; the effective stop is the highest among fixed, trailing and channel (on ties the first wins);
    * channel trailing (`trailing_channel_bars` = N): floor_t = minimum of the N previous bars
      (`channel_floor`, NaN if t < N); for each trade level_a = floor_a and level_t = max(level_{t−1},
      floor_t), so it rises and does not fall, it is reset at every entry and uses only data up to t−1. The floor is
      computed on the whole series, not on the backtest's stretch: `channel_floor` (already computed, cut like
      `close`) is passed by the caller; without it, it is computed from the lows received;
    * at every bar: open beyond the level -> exit at the open (gap); low at the stop ->
      exit at the stop, even if the high touches the target (prudent rule); high at the
      target -> exit at the target;
    * with `next_open` the entry bar checks only low and high; with `close`
      also the gap, because the whole bar is in position. The level P_in(1 − sl) exceeds
      the open when slippage is greater than sl/(1 − sl), i.e. sl (or tr) < s/(1 + s): with
      s = sl = 1% it stays below (0.9999·O). With `next_open` the exit by stop or trailing on the
      entry bar is therefore at min(level, open), never above the open, as with `close`; the
      target does not have this limit (it is always above P_in);
    * the signal-exit bar is not checked (it sells at the open, before the rest);
    * after the exit it stays out until the signal goes back to 0: a stretch with signal 1
      gives at most one trade;
    * the exit is a normal sale at price X: executed at X·(1 − s), with commission.
      If it happens on the entry bar (`same_bar`) the bar's return is
      (X(1 − s)/P_in)·(1 − c)² − 1 and the turnover 2.
    Missing high or low (NaN) are max(O, C) and min(O, C); a missing open is
    the previous close, as in the reference price.

    `lens` (optional, only with active stops): finer candles (`high` and
    `low` columns, index in ascending order with the same dates as the bars) for the
    **ambiguous bars** only, those that without an opening gap touch stop (fixed or
    trailing) and target in the same candle. The bar's sub-candles are walked in order
    (window [start of t, min(start of t+1, start of t + duration)), with the
    duration from `lens_interval`, see `lens_duration` and `_lens_reader`; without
    `lens_interval` the last bar does not use the lens) checked and complete: the first
    that touches only one level decides the exit, at the stop or at the target as always.
    Missing, inconsistent or incomplete sub-candles, one that touches both levels,
    none that touches one or (with the trailing) a new peak before the decision
    -> prudent rule. Levels and trailing peak stay those of the start of the bar; the
    other bars do not change. `PositionPath.lens` counts `ambiguous_bars`, `resolved`
    (decided by the lens) and `unresolved` (prudent rule); `used` is true if the stops
    are active (without stops the lens is not needed).
    """
    check_execution(execution)
    check_bps("fee_bps", fee_bps)
    check_bps("slippage_bps", slippage_bps)
    sl = check_exit_level("stop_loss_pct", stop_loss_pct)
    tp = check_exit_level("take_profit_pct", take_profit_pct)
    tr = check_exit_level("trailing_pct", trailing_pct)
    ch = check_channel_bars(trailing_channel_bars)
    c = close.to_numpy(dtype=float)
    check_close(c, close.index)
    o = None if open_ is None else open_.to_numpy(dtype=float)
    ref, _ = _reference_price(c, o, execution)
    fee, slip = fee_bps / 10_000, slippage_bps / 10_000
    h_req = held.to_numpy(dtype=float)
    idx = close.index

    if sl is None and tp is None and tr is None and ch is None:
        returns, turnover, price = _returns_core(c, ref, h_req, fee, slip)
        lens_stats = None
        if lens is not None:
            check_lens(lens)
            lens_duration(lens_interval)
            lens_stats = {"used": False, "ambiguous_bars": 0, "resolved": 0, "unresolved": 0}
        return PositionPath(pd.Series(returns, index=idx), pd.Series(turnover, index=idx),
                            pd.Series(price, index=idx), held, lens=lens_stats)

    if high is None or low is None:
        raise ValueError("Stop loss, take profit, trailing stop and channel trailing require the columns "
                                                  "'high' and 'low'.")
    opens, hi, lo = exit_bars(c, o, high.to_numpy(dtype=float), low.to_numpy(dtype=float))
    ch_floor = None
    if ch is not None:
        ch_floor = (_channel_floor(lo, ch) if channel_floor is None
                    else np.asarray(channel_floor, dtype=float))
        if len(ch_floor) != len(c):
            raise ValueError(f"channel_floor must have {len(c)} values, like close (it has {len(ch_floor)}).")
    h_bin = (h_req > 0).astype(float)
    frac = [None if v is None else v / 100 for v in (sl, tp, tr)]      # from percentages to fractions
    lens_bar = _lens_reader(idx, lens, hi, lo, lens_duration(lens_interval)) if lens is not None else None
    exits, lens_stats = _protective_exits(c, opens, hi, lo, ref, h_bin, execution, slip, *frac, lens_bar=lens_bar,
                                          ch_floor=ch_floor)

    h_eff = h_req.copy()
    ref_eff = ref.copy()
    starts = set(np.flatnonzero((h_bin > 0) & (np.concatenate(([0.0], h_bin[:-1])) == 0)).tolist())
    same_bar = {}
    for t, (x, _) in exits.items():
        end = t
        while end < len(h_eff) and h_bin[end] > 0:
            end += 1
        h_eff[t:end] = 0.0
        ref_eff[t] = x
        if t in starts:
            same_bar[t] = float(ref[t] * (1 + slip))
    returns, turnover, price = _returns_core(c, ref_eff, h_eff, fee, slip)
    for t, p_in in same_bar.items():
        fill = exits[t][0] * (1 - slip)
        returns[t] = (1 + returns[t]) * (fill / p_in) * (1 - fee) ** 2 - 1
        turnover[t] = 2.0
        price[t] = fill
    blocked = bool(len(h_eff) and h_bin[-1] > 0 and h_eff[-1] == 0)
    return PositionPath(pd.Series(returns, index=idx), pd.Series(turnover, index=idx), pd.Series(price, index=idx),
                        pd.Series(h_eff, index=idx), {t: r for t, (_, r) in exits.items()}, same_bar, blocked,
                        {"used": True, **lens_stats} if lens is not None else None)


def position_returns(
    close: pd.Series,
    open_: pd.Series | None,
    held: pd.Series,
    fee_bps: float,
    execution: str = "next_open",
    slippage_bps: float = 0.0,
) -> tuple[pd.Series, pd.Series, pd.Series]:
    """
    Per-bar returns of a position `held` (h_t = signal of t-1).

    Returns (returns, turnover, execution price). The order born from the
    signal of t-1 is executed on bar t at the reference price R_t:
    open(t) with `next_open`, close(t-1) with `close`; slippage moves it
    against you (more expensive purchase, lower sale). So:

        entry bar  (C_t / P_t)·(1 − c) − 1
        exit bar   (P_t / C_{t-1})·(1 − c) − 1
        in position  C_t / C_{t-1} − 1
        flat         0

    with c = fee_bps / 10000, paid multiplicatively on the execution
    bar. A missing open (NaN, infinite or <= 0) is replaced by the previous
    close; a non-finite or <= 0 close is an error (`ValueError`),
    because it would make the equity NaN or negative. It is `position_path` without stops: the same formula
    used by `backtest`, by `research.window_returns` and, in matrix form, by
    `optimization.sma_grid_vectorized`.
    """
    path = position_path(close, open_, held, fee_bps, execution, slippage_bps)
    return path.returns, path.turnover, path.price


def scale_exposure(returns, entry_mask, w: float) -> np.ndarray:
    """
    Per-bar returns when at every BUY only the share `w` of the cash is invested.

    `returns` are the per-bar returns at 100% (from `position_path`),
    `entry_mask` is true on the bars where a BUY is executed, `w` is in (0, 1].
    As in the bot (`core.engine._buy_quantity`) the share is fixed at entry
    and **not rebalanced**: it is not «w × the bar's return». With
    G_t = product of (1 + r) from the current trade's entry bar up to
    t, the value inside trade k is

        V_t = (1 − w) + w · G_t
        E_t = E_0 · Π_{j<k} V_end,j · V_t

    and the bar's return is E_t / E_{t−1} − 1. After the sale r = 0,
    so G and V stay still until the next BUY. The bars before the first
    entry stay as they were (with no position they are 0). Commissions and
    slippage, already inside `returns`, thus weigh only on the invested share:
    at entry w·E·c.

    All in numpy, no loops, on one series (one dimension). G is not a
    product over the whole series (with extreme costs it would fall below 1e-308 and
    lose precision): log G_t is the difference between the cumulative sum of
    log(1 + r) at bar t and the one at the bar before the trade's entry.
    The sums do not underflow and the error stays of the order of 1e-13
    even after thousands of trades. The bar's return is V_t / V_{t−1},
    with V_{t−1} = 1 at entry.
    """
    if not (np.isfinite(w) and 0 < w <= 1):
        raise ValueError(f"w must be a finite number between 0 (excluded) and 1 (included), received {w!r}.")
    r = np.asarray(returns, dtype=float)
    entry = np.asarray(entry_mask, dtype=bool)
    if r.ndim != 1 or entry.shape != r.shape:
        raise ValueError("returns and entry_mask must be one-dimensional series of the same length.")
    starts = np.flatnonzero(entry)
    if not len(starts):
        return r.copy()
    with np.errstate(divide="ignore"):
        log_growth = np.cumsum(np.log1p(r))           # log Π (1 + r) from the start
    # Value at the entry of each stretch (the bar before; 0 if the entry is on the first bar).
    base = np.where(starts > 0, log_growth[np.maximum(starts - 1, 0)], 0.0)
    trade = np.cumsum(entry) - 1                      # index of the current trade, −1 before the first
    inside = trade >= 0
    value = np.ones_like(r)                           # V_t
    with np.errstate(invalid="ignore", over="ignore"):
        value[inside] = (1 - w) + w * np.exp(log_growth[inside] - base[trade[inside]])
    previous = np.concatenate(([1.0], value[:-1]))
    previous[entry] = 1.0                             # at entry it restarts from the cash: V_{t−1} = 1
    out = r.copy()                                    # before the first entry: returns at 100%
    out[inside] = value[inside] / previous[inside] - 1
    return out


def path_trades(path: PositionPath, execution: str) -> pd.DataFrame:
    """
    Executions (BUY and SELL) of a `PositionPath`, with a `reason` column.

    Without protective exits it is `_trades_from_positions` with `reason = "signal"`.
    With stops: a protective exit has the date of the bar where it happens (even
    with `execution="close"`, where signal orders have the date of the
    signal bar) and its executed price; a trade opened and closed in the
    same bar gives two rows, BUY before SELL.
    """
    if not path.exit_reason:
        trades = _trades_from_positions(path.held, path.price, execution)
        trades["reason"] = "signal"
        return trades
    held = path.held.to_numpy()
    price = path.price.to_numpy()
    prev = np.concatenate(([0.0], held[:-1]))
    rows = []                                          # (bar, order, date, side, price, reason)
    for i in np.flatnonzero(held != prev):
        buy = held[i] > prev[i]
        protective = not buy and i in path.exit_reason
        when = i if execution == "next_open" or protective else max(i - 1, 0)
        rows.append((i, 0 if buy else 1, when, "BUY" if buy else "SELL", price[i],
                     path.exit_reason[i] if protective else "signal"))
    for i, p_in in path.same_bar.items():
        rows.append((i, 0, i if execution == "next_open" else max(i - 1, 0), "BUY", p_in, "signal"))
        rows.append((i, 1, i, "SELL", price[i], path.exit_reason[i]))
    rows.sort(key=lambda r: (r[0], r[1]))
    index = path.held.index
    return pd.DataFrame({"side": [r[3] for r in rows], "price": np.array([r[4] for r in rows], dtype=float),
                         "reason": [r[5] for r in rows]}, index=index[[r[2] for r in rows]])


def _trades_from_positions(held: pd.Series, price: pd.Series, execution: str) -> pd.DataFrame:
    """
    One row for every change of the held position (BUY or SELL).

    `next_open`: date of the execution bar and executed price (its open).
    `close`: date of the signal bar (the previous one) and its close.
    """
    delta = held.diff().fillna(held).to_numpy()
    where = np.flatnonzero(delta != 0)
    when = where if execution == "next_open" else np.maximum(where - 1, 0)
    return pd.DataFrame(
        {"side": np.where(delta[where] > 0, "BUY", "SELL"), "price": price.to_numpy()[where]},
        index=held.index[when],
    )


# ================================================================ Metrics
def compute_metrics(
    strategy_returns: pd.Series,
    asset_returns: pd.Series,
    equity: pd.Series,
    trades: pd.DataFrame,
    initial_capital: float,
    risk_free_rate: float = 0.0,
    bars_per_year: int | None = None,
    fee_bps: float = 0.0,
    positions: pd.Series | None = None,
    confidence: bool = False,
) -> dict:
    """
    Standard performance metrics.

    Annualized with `bars_per_year` bars a year; if it is None the factor is
    measured from the dates (`effective_bars_per_year`), as Vibe-Trading does for
    series whose market is unknown. `asset_returns` are the benchmark's
    per-bar returns over the same period: the backtest passes those
    of Buy & Hold with entry commission.

    Per-trade statistics are net of `fee_bps` (entry and exit).
    `positions` is the position held per bar and is used by `exposure_pct`
    (share of bars with a position; `None` if not given). Sortino with the
    standard downside deviation, `√(mean(min(excess, 0)²))` over all the
    bars; Calmar = CAGR / |max drawdown| (`None` without drawdown);
    `max_drawdown_duration_bars` = maximum number of consecutive bars with
    the equity below the previous maximum.

    With `confidence=True` it adds `expectancy_ci95_pct` and `win_rate_ci95_pct`,
    the 95% bootstrap intervals on the net PnL per trade
    (`metrics.trade_confidence`: 2000 resamples, fixed seed). It is off
    by default because grid and genetic search call this
    function for every candidate.
    """
    n = len(strategy_returns)
    bpy = int(bars_per_year) if bars_per_year else effective_bars_per_year(strategy_returns.index)
    years = max(n / bpy, 1e-9)

    final_equity = float(equity.iloc[-1]) if n else initial_capital
    total_return = final_equity / initial_capital - 1
    cagr = (final_equity / initial_capital) ** (1 / years) - 1 if final_equity > 0 else -1.0

    vol = float(strategy_returns.std(ddof=0) * np.sqrt(bpy))
    excess = strategy_returns - risk_free_rate / bpy
    std = excess.std(ddof=0)
    sharpe = float(excess.mean() / std * np.sqrt(bpy)) if std > 0 else 0.0

    downside = float(np.sqrt((excess.clip(upper=0.0) ** 2).mean())) if n else 0.0
    sortino = float(excess.mean() / downside * np.sqrt(bpy)) if downside > 0 else 0.0

    running_max = equity.cummax()
    drawdown = equity / running_max - 1
    max_dd = float(drawdown.min()) if n else 0.0
    calmar = cagr / abs(max_dd) if max_dd < 0 else None
    dd_duration = run = 0
    for under in (equity < running_max).to_numpy():
        run = run + 1 if under else 0
        dd_duration = max(dd_duration, run)
    exposure = float((positions != 0).mean()) if positions is not None and len(positions) else None

    buy_hold = float((1 + asset_returns).prod() - 1)

    # Statistics on the complete round trips (BUY -> SELL), net of commissions.
    rt = round_trip_stats(trades, equity.index, fee_bps)
    ci = {}
    if confidence:
        rows = round_trip_rows(trades, equity.index, fee_bps)
        ci = trade_confidence([r["net_pct"] for r in rows if r["status"] == "closed"])

    return {
        "start": time_formatter(strategy_returns.index)(strategy_returns.index[0]) if n else None,
        "end": time_formatter(strategy_returns.index)(strategy_returns.index[-1]) if n else None,
        "bars": n,
        "bars_per_year": bpy,
        "initial_capital": round(initial_capital, 2),
        "final_equity": round(final_equity, 2),
        "total_return_pct": round(total_return * 100, 2),
        "cagr_pct": round(cagr * 100, 2),
        "annual_volatility_pct": round(vol * 100, 2),
        "sharpe_ratio": round(sharpe, 3),
        "sortino_ratio": round(sortino, 3),
        "max_drawdown_pct": round(max_dd * 100, 2),
        "max_drawdown_duration_bars": int(dd_duration),
        "calmar_ratio": round(calmar, 3) if calmar is not None else None,
        "exposure_pct": round(exposure * 100, 2) if exposure is not None else None,
        "buy_and_hold_return_pct": round(buy_hold * 100, 2),
        "num_trades": int(len(trades)),
        **rt,
        **ci,
    }


# ============================================================== Strategies by name
# Public functions of the registry, used by the API, the site, the studies and the bot.
def _received(value) -> str:
    """Value received in the messages: repr, truncated to 40 characters with «…» (like the jobs' KIND_DETAIL)."""
    if isinstance(value, str) and len(value) > 40:
        value = value[:40] + "…"
    return repr(value)


def strategy_names() -> tuple[str, ...]:
    """Registered names, in registration order (moving averages, RSI/MACD, volatility breakout)."""
    return tuple(_REGISTRY)


def strategy_class(name) -> type[BaseStrategy]:
    """Class registered under that name; ValueError with STRATEGY_CHOICE_TEXT if unknown."""
    cls = _REGISTRY.get(name) if isinstance(name, str) else None
    if cls is None:
        raise ValueError(STRATEGY_CHOICE_TEXT.format(choices=list(_REGISTRY), received=_received(name)))
    return cls


def strategy_specific_fields(name: str) -> tuple[str, ...]:
    """Specific fields of the strategy (those of `param_specs`, in the dataclass's order)."""
    return tuple(s.name for s in strategy_class(name).param_specs)


def all_strategy_fields() -> frozenset[str]:
    """Union of the specific fields of all the registered strategies."""
    return frozenset(s.name for cls in _REGISTRY.values() for s in cls.param_specs)


def make_strategy(name: str, params: Mapping[str, Any] | None = None) -> BaseStrategy:
    """
    Strategy `name` with the parameters `params` (fields of its dataclass; missing = defaults).
    Unknown name → ValueError STRATEGY_CHOICE_TEXT; keys that are not dataclass fields →
    ValueError STRATEGY_FIELDS_TEXT; `__post_init__` errors pass through as they are.
    """
    cls = strategy_class(name)
    values = dict(params or {})
    allowed = {f.name for f in dataclasses.fields(cls.params_class)}
    unknown = sorted(str(k) for k in values if k not in allowed)
    if unknown:
        raise ValueError(STRATEGY_FIELDS_TEXT.format(strategy=name, unknown=unknown,
                                                     allowed=sorted(strategy_specific_fields(name))))
    return cls(cls.params_class(**values))


def strategy_from_params(params) -> BaseStrategy:
    """
    Registered strategy whose `params_class` is exactly the type of `params` (ValueError if none).
    At most one: `_register` rejects two strategies with the same parameters dataclass.
    """
    for cls in _REGISTRY.values():
        if cls.params_class is type(params):
            return cls(params)
    raise ValueError(f"no strategy registered for the parameters {type(params).__name__}")
