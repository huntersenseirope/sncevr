# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""
core/engine.py
==============
The bot's engine: connects data -> strategy -> broker in a periodic cycle.

A cycle (`run_cycle`) strings together the steps of `core/pipeline.py`: data ->
signal -> `Target` -> `RiskManager` -> `Sizer` -> `Executor` -> recording.

The loop runs as an asyncio task in the same process as the web server, so a
single container (Oracle VM) hosts both the API and the bot. The
blocking operations (data download, Pandas computations) are delegated to a
thread with `asyncio.to_thread` so as not to block FastAPI's event loop.
"""

from __future__ import annotations

import asyncio
import copy
import dataclasses
import functools
import hashlib
import inspect
import json
import math
import os
import re
import sys
import threading
import time
from collections import deque
from datetime import datetime, timezone
from typing import Callable

import numpy as np
import pandas as pd

from config import Settings
from core.bot_months import BOT_MONTHS_RULE, month_digests, monthly_from_digests
from core.bot_results import BotResults
from core.pipeline import (  # noqa: F401  (fit_quantity and _MAX_FIT_STEPS: this module's long-standing names)
    _MAX_FIT_STEPS,
    AccountView,
    ChainedRisk,
    DataGuard,
    Executor,
    OrderIntent,
    ProtectionRisk,
    RatingFilter,
    RiskContext,
    RiskManager,
    Sizer,
    Sizing,
    StrategyExits,
    Target,
    account_view,
    exit_intent,
    find_protection,
    fit_quantity,
    sizer_from_settings,
    stop_distance,
    target_from_signal,
)
from core.pipeline import _ORDER_REASONS, BOT_EXIT_REASONS, MANUAL_FLATTEN_REASON, RISK_STOP_REASON, make_client_id, parse_uncertain_symbols   # on a separate line: fewer conflicts with other branches
from core import approval as _approval                                                      # on a separate line: fewer conflicts with other branches
from core.approval import Approvals
from core.telegram_bot import DECLINE, PROCEED                                                 # same button texts as the commands
from execution.broker import STATUS_FILLED, BaseBroker, PaperBroker, create_broker
from strategy.quant_model import (
    DEFAULT_STRATEGY,
    BaseStrategy,
    InsufficientDataError,
    MovingAverageCrossover,
    StrategyParams,
    make_strategy,
)
from strategy.metrics import infer_market
from strategy.rating import TIMEFRAME_PERIODS, last_closed, technical_rating
from utils import data_fetcher as _data_fetcher
from utils.candle_checks import SUSPICIOUS_WINDOW, recent_gaps, report_skeleton, suspicious_bars, validate_ohlcv
from utils.data_fetcher import MarketDataFetcher, bar_age, clamp_period, interval_timedelta, order_block_reason
from utils.logger import get_logger

logger = get_logger(__name__)


def _fit(qty: float, fill: float, fee_bps: float, budget: float) -> float:
    # Goes through this module on every call: whoever replaces `core.engine.fit_quantity`
    # (the tests do) also changes the engine's sizer.
    return fit_quantity(qty, fill, fee_bps, budget)


def _block_reason(info, now: pd.Timestamp | None = None) -> str | None:
    return order_block_reason(info, now)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _utc_now() -> pd.Timestamp:
    # Read by the module on every call: whoever replaces `utils.data_fetcher.utc_now` (the tests
    # do, and the mock series ends at that time) also moves the engine's clock.
    return _data_fetcher.utc_now()


def _utc_iso(ts: pd.Timestamp) -> str:
    """ISO with «+00:00» of a UTC instant without a zone (like `evaluated_at`)."""
    return pd.Timestamp(ts).tz_localize("UTC").isoformat()


def _naive_or_none(value) -> pd.Timestamp | None:
    """ISO instant in UTC without a zone, or None if it is not a readable date."""
    if not isinstance(value, str) or not value:
        return None
    try:
        return _naive_utc(value)
    except (TypeError, ValueError):
        return None


def _naive_utc(value) -> pd.Timestamp:
    """Instant in UTC without a zone, like the data index (a clock with a zone is converted)."""
    ts = pd.Timestamp(value)
    return ts.tz_convert("UTC").tz_localize(None) if ts.tzinfo is not None else ts


# Version of the engine rules that decide the signal (closed candles, key): changing it
# invalidates the saved keys. The strategy's code has its own fingerprint (`_code_fingerprint`).
SIGNAL_KEY_VERSION = 2

# With the kill_switch active no new BUYs (sales, stops and strategy exits pass).
KILL_SWITCH_TEXT = ("BUY not sent: kill_switch active (Close everything and stop); it is cleared with "
                                        "POST /api/bot/resume or “Resume”")

# «Proceed» waits at most this long for a running cycle; then the order goes back to waiting («tap again»).
APPROVE_LOCK_TIMEOUT = 15.0
CYCLE_BUSY_TEXT = "cycle running, tap again"
NO_TELEGRAM_TEXT = ("BOT_MODE=approval but Telegram is not configured (TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID): "
                    "no new strategy order")

# Candle quality in the bot. `status.data.quality` (and
# `/api/data-health` → `quality`) additionally has:
# "block_reasons": [ "candle_errors" | "recent_gaps" | "suspicious_bar" ]   # the first two only with
# # DATA_QUALITY_BLOCK=true; "suspicious_bar" is there even with the block off
# "blocked_since": ISO | None      # first time, consecutively, with block_reasons not empty (engine time)
#   "window": {..., "recent_gaps": {window_minutes, since, gaps, last} | None, "suspicious_bar": ISO | None}
# A response without these keys (older server) means «no calendar, no block for gaps».
# Times: `blocked_since` (and `quality_alerted_at` in the status.json of the bot without a VM) are ISO in UTC with «+00:00»,
# like `evaluated_at`; the candles' instants (`recent_gaps.since`, `last.from`/`to`, `last_bad_bar`) stay
# ISO without a zone, in UTC, like the data index.
# `quality_alerted_at`: last «for more than …» alert, or the last cycle in which the alert was held back because another
# suspension (old data, market closed, insufficient data, archive) took precedence: the wait restarts from there.
# Only the exit from the strategy's signal (target at weight 0 without a risk reason) can wait for the
# candle after an anomalous candle; any exit with a risk reason passes immediately.
_SIGNAL_EXIT_REASONS = (None, "", "signal")
QUALITY_BLOCK_REASONS = ("candle_errors", "recent_gaps", "suspicious_bar")
# Text of the block for recent gaps (in `orders_blocked`, joined with the others with «; »).
RECENT_GAPS_BLOCK_TEXT = ("gaps in the candles of the last hour ({n}, latest from {start} to {end}): no new "
                                                    "BUY (DATA_QUALITY_BLOCK; exits go through)")
# Anomalous candle: if the last closed candle is suspect no new BUY in that cycle; with DATA_QUALITY_BLOCK
# the strategy's exits (signal at 0, StrategyExits) also wait for the next candle.
SUSPICIOUS_BAR_BLOCK_TEXT = "anomalous candle {bar}: no new BUY in this cycle"
SUSPICIOUS_BAR_EXITS_TEXT = " (DATA_QUALITY_BLOCK: the strategy's exits wait for the next candle)"
# ERROR in the logs (and yellow warning in the bot without a VM) if the new BUYs stay suspended for long: after
# max(QUALITY_ALERT_AFTER, 2 candles), then with the same cadence. `{after}`: «2 hours», «2 days»…
QUALITY_ALERT_AFTER = pd.Timedelta(hours=2)
QUALITY_ALERT_TEXT = "new BUYs suspended for more than {after} because of candle quality: {reason}"


def _duration_text(delta: pd.Timedelta) -> str:
    """"2 hours", "1 hour", "2 days", "90 minutes" for the alert texts."""
    minutes = int(delta.total_seconds() // 60)
    if minutes % (24 * 60) == 0:
        n, one, many = minutes // (24 * 60), "day", "days"
    elif minutes % 60 == 0:
        n, one, many = minutes // 60, "hour", "hours"
    else:
        n, one, many = minutes, "minute", "minutes"
    return f"{n} {one if n == 1 else many}"

# Technical consensus filter (RATING_FILTER): the 1d consensus is reused for 15 minutes (the bot's cycles
# are normally every 60 s; the closed daily candle changes once a day).
RATING_FILTER_TTL = 900

# A Yahoo 5d candle covers 5 trading days, i.e. up to 7 calendar days: so as not to
# consider it closed too early (look-ahead) the bot gives it 7 days.
_BOT_CANDLE_DURATION = {"5d": pd.Timedelta(days=7)}

# Margin after the candle's end: the close just made may still be touched up by the source.
_CLOSE_GRACE = pd.Timedelta(minutes=1)


@functools.lru_cache(maxsize=64)
def candle_duration(interval: str) -> pd.Timedelta:
    """Duration of a candle to decide whether it is closed (prudent for 5d: 7 days)."""
    return _BOT_CANDLE_DURATION.get(interval) or interval_timedelta(interval)


@functools.lru_cache(maxsize=64)
def _close_margin(interval: str) -> pd.Timedelta:
    """Margin after the candle's end: one minute, at most a fifth of the duration."""
    return min(_CLOSE_GRACE, candle_duration(interval) / 5)


def _fetched_time(info) -> pd.Timestamp | None:
    """Time of the data download (UTC without a zone), or None if the source does not say it (0 or missing)."""
    value = getattr(info, "fetched_at", None)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
        return None
    return pd.Timestamp(float(value), unit="s")


@functools.lru_cache(maxsize=None)
def _code_fingerprint(cls: type) -> str:
    """
    Qualified name of the strategy plus a fingerprint of its module's source: a deploy that
    changes the code (even module functions used by `generate_signals`) invalidates the saved
    keys without anyone having to remember to change a constant. A change to something else
    in the same module only costs one more recomputation.
    """
    try:
        source = inspect.getsource(sys.modules[cls.__module__]).encode()
    except (KeyError, OSError, TypeError):      # source not available: the method's bytecode
        code = getattr(cls.generate_signals, "__code__", None)
        source = repr((code.co_code, code.co_consts)).encode() if code else repr(cls).encode()
    return f"{cls.__module__}.{cls.__qualname__}:{hashlib.sha256(source).hexdigest()[:12]}"


# Fields that `run_cycle` adds or rewrites on top of `strategy.latest_signal`'s output: remove
# these (and put back the strategy's `close` and `action`) from `last_signal` and the evaluated signal comes back.
_ENGINE_SIGNAL_FIELDS = frozenset({
    "signal_bar_close", "close", "crossover", "action", "order", "skipped", "data_source",
    "orders_blocked", "evaluated_at", "signal_key", "signal_reused", "order_saved", "strategy_exit",
})


def _naive_info(info):
    """`DataInfo` with the last candle in UTC without a zone, like the index (a custom fetcher with a zone)."""
    last = getattr(info, "last_bar", None)
    if last is None or not dataclasses.is_dataclass(info):
        return info
    try:
        ts = pd.Timestamp(last)
    except (ValueError, TypeError):
        return info                               # unreadable: DataGuard will say so
    return dataclasses.replace(info, last_bar=_naive_utc(ts).isoformat()) if ts.tzinfo is not None else info


def _check_index(data):
    """
    Data index in UTC without a zone (with a zone it is converted), ascending and without duplicates:
    otherwise «last candle» and closed candles would make no sense (`ValueError`).
    """
    index = data.index
    if not isinstance(index, pd.DatetimeIndex):
        raise ValueError(f"Invalid data index: a date index was expected, found {type(index).__name__}")
    if index.tz is not None:
        data = data.copy()
        data.index = index = index.tz_convert("UTC").tz_localize(None)
    if index.has_duplicates:
        raise ValueError(f"Invalid data index: duplicate dates ({index[index.duplicated()][0]})")
    if not index.is_monotonic_increasing:
        raise ValueError("Invalid data index: dates not increasing")
    return data


def _strategy_output_from(last_signal) -> dict | None:
    """Strategy exit rebuilt from a saved `last_signal`, or None if it cannot be."""
    if not isinstance(last_signal, dict) or not {"signal_bar_close", "crossover", "signal"} <= set(last_signal):
        return None
    raw = {k: v for k, v in last_signal.items() if k not in _ENGINE_SIGNAL_FIELDS}
    # Only integer 0 or 1: a tampered last_signal must not turn into an order.
    if isinstance(raw["signal"], bool) or raw["signal"] not in (0, 1) or not isinstance(raw["signal"], int):
        return None
    raw["close"], raw["action"] = last_signal["signal_bar_close"], last_signal["crossover"]
    return raw


_INSUFFICIENT = re.compile(r"need at least (\d+) bars, received (\d+)")


def _real(value) -> float | None:
    """`value` as a float if it is a finite real number (not a boolean), otherwise None."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    value = float(value)
    return value if math.isfinite(value) else None


def _entry_order(broker, symbol: str, position: float | None):
    """
    The executed BUY that opened the open position on `symbol` (None if flat or if the broker does not
    keep an order ledger). The bot is long-only and buys only from flat: it is the symbol's
    last executed BUY.
    """
    if not position or position <= 0:
        return None
    orders = getattr(broker, "orders", None)
    if not isinstance(orders, list):
        return None
    for order in reversed(orders):
        if getattr(order, "symbol", None) == symbol and getattr(order, "side", None) == "BUY" \
                and getattr(order, "status", None) == STATUS_FILLED:
            return order
    return None


def _entry_price(broker, symbol: str, position: float | None) -> float | None:
    """Executed price of the BUY that opened the open position on `symbol` (see `_entry_order`)."""
    order = _entry_order(broker, symbol, position)
    return _real(getattr(order, "price", None)) if order is not None else None


def with_exit_levels(strategy: BaseStrategy, cfg) -> BaseStrategy:
    """
    The strategy with the configuration's exit levels (STOP_LOSS_PCT, TAKE_PROFIT_PCT, TRAILING_PCT, plus TRAILING_CHANNEL_BARS): with all off it is the same object; otherwise a strategy
    of the same class with the four parameter fields replaced (the off ones to None). So bot and
    backtest read the stops from the same source.
    """
    from strategy.quant_model import EXIT_LIMITS     # local: the strategies' import line stays as it is

    levels = {name: getattr(cfg, name, None) for name in (*EXIT_LIMITS, "trailing_channel_bars")}
    if all(v is None for v in levels.values()):
        return strategy
    return type(strategy)(dataclasses.replace(strategy.params, **levels))


def _share_pct(value) -> float:
    """Share of cash per BUY as the bot applies it, limited to [0, 100].

    Settings rejects non-finite values at startup: the 0 for NaN stays only as a safeguard
    for hand-built configurations.
    """
    pct = float(value)
    return 0.0 if math.isnan(pct) else min(max(pct, 0.0), 100.0)


def _fixed_quantity(value) -> float:
    """TRADE_QUANTITY if the bot uses it (a number > 0, like `sizer_from_settings`), otherwise 0."""
    qty = float(value)
    return qty if math.isfinite(qty) and qty > 0 else 0.0


def _sizer_name(cfg) -> str:
    """The bot's sizing as `sizer_from_settings` chooses it: volatility, fixed or percent."""
    sizer = str(getattr(cfg, "sizer", "auto") or "auto")
    if sizer == "volatility":
        return "volatility"
    if sizer == "fixed" or (sizer == "auto" and _fixed_quantity(cfg.trade_quantity) > 0):
        return "fixed"
    return "percent"


def strategy_from_settings(cfg) -> BaseStrategy:
    """
    The bot's strategy from the configuration (STRATEGY, STRATEGY_PARAMS). For moving averages
    exactly the usual object (SHORT_WINDOW/LONG_WINDOW windows, capital, fees, slippage); for
    the others `make_strategy` with the STRATEGY_PARAMS fields plus capital, fees and slippage. The strategy's
    stops are not read here.
    """
    name = getattr(cfg, "strategy", None) or DEFAULT_STRATEGY
    if name == DEFAULT_STRATEGY:
        return MovingAverageCrossover(
            StrategyParams(
                short_window=cfg.short_window,
                long_window=cfg.long_window,
                initial_capital=cfg.initial_capital,
                fee_bps=cfg.fee_bps,
                slippage_bps=cfg.slippage_bps,
            )
        )
    return make_strategy(name, {**(getattr(cfg, "strategy_params", None) or {}),
                                "initial_capital": cfg.initial_capital, "fee_bps": cfg.fee_bps,
                                "slippage_bps": cfg.slippage_bps})


# The bot's equity history: same columns as the equity.csv of the bot without a VM
# (tools/bot_once.py, EQUITY_FIELDS plus order_reason). In memory at most EQUITY_HISTORY_MAX rows;
# with the archive on it is read from equity_snapshots.
EQUITY_ROW_FIELDS = ("timestamp", "price", "cash", "equity", "position", "action", "data_source",
                     "orders_blocked", "order_reason")
EQUITY_HISTORY_MAX = 2_000

# Months of the bot's account (rule in core/bot_months.py): GET /api/bot/equity/monthly.
# 60 s cache (monotonic clock) so as not to redo the archive's aggregate at every refresh of the panel;
# a written cycle (store.writes) or a failed write renews it. Only one read at a time
# (`_months_lock`): requests that arrive together with an expired cache wait for the one in progress and get a
# copy of it, instead of redoing the aggregate one after the other each holding the archive's lock. Beyond
# BOT_MONTHS_SLOW_SECONDS of reading with the archive's lock held (the cycle that writes waits; the wait for the lock
# before the read does not count) a WARNING in the logs.
BOT_MONTHS_CACHE_SECONDS = 60
BOT_MONTHS_SLOW_SECONDS = 2.0
BOT_MONTHS_MEMORY = "From the server memory: only the latest cycles (at most 2000), reset on restart"
BOT_MONTHS_FAILED_WRITES = "Archive with failed writes: the cycles not written are not in the months"
_monotonic = time.monotonic


def equity_row(signal: dict, account: dict, symbol: str) -> dict:
    """Equity row of a cycle: account after the cycle, action and reason of the executed order (if any)."""
    order = signal.get("order") or {}
    return {
        "timestamp": signal.get("evaluated_at"), "price": signal.get("close"), "cash": account.get("cash"),
        "equity": account.get("equity"), "position": (account.get("positions") or {}).get(symbol, 0),
        "action": signal.get("action"), "data_source": signal.get("data_source"),
        "orders_blocked": signal.get("orders_blocked"),
        # Only the reason of an executed order (a rejection's is an error message), like bot_once.
        "order_reason": order.get("reason") if order.get("status") == STATUS_FILLED else None,
    }


class CycleBusy(RuntimeError):
    """A cycle is already running: no effect, it can be retried (the API answers 409)."""


def strategy_log_line(engine) -> str:
    """
    INFO line with the bot's strategy and its specific parameters, the same in the continuous cycle
    (`TradingEngine._loop`) and in the mode without a VM (`tools/bot_once.py`): «Bot strategy: 'name', parameters
    k=v, …» (or «none»).
    """
    name, params = engine.strategy_summary()
    return f"Bot strategy: {name!r}, parameters " + (", ".join(f"{k}={v!r}" for k, v in params.items()) or "none")


class TradingEngine:
    def __init__(
        self,
        cfg: Settings,
        strategy: BaseStrategy | None = None,
        fetcher: MarketDataFetcher | None = None,
        broker: BaseBroker | None = None,
        sizer: Sizer | None = None,
        risk: RiskManager | None = None,
        clock: Callable[[], pd.Timestamp] | None = None,
        rating_fetcher: MarketDataFetcher | None = None,
    ) -> None:
        self.cfg = cfg
        self.symbol = cfg.symbol
        # Period the fetcher will really use: reduced if too long for the interval.
        self.data_period = clamp_period(cfg.data_period, cfg.data_interval)
        self.strategy = strategy or strategy_from_settings(cfg)
        self.fetcher = fetcher or MarketDataFetcher(
            source=cfg.data_source, cache_ttl_seconds=min(cfg.loop_interval_seconds, 300),
            fallback=getattr(cfg, "data_fallback", None) or None
        )
        self.broker = broker or create_broker(cfg)
        # Cycle steps (core/pipeline.py): normally those of the configuration.
        self.sizer: Sizer = sizer or sizer_from_settings(cfg, fit=_fit)
        # Strategy exits in the bot: the configuration's levels enter the
        # parameters of the strategy built here (with the defaults it is the same object); a strategy passed in
        # from outside carries its own. None with the stops off: no new line of the cycle is executed.
        if strategy is None:
            self.strategy = with_exit_levels(self.strategy, cfg)
        self.exits: StrategyExits | None = StrategyExits.from_params(self.strategy.params)
        self._exits_loaded = False            # state taken from last_signal at the first cycle
        # /api/status (event loop) and the cycle (asyncio.to_thread) may load together: a single load.
        self._exits_load_lock = threading.Lock()
        if self.exits is not None and self.exits.stop_loss_pct is not None \
                and float(getattr(cfg, "risk_stop_loss_pct", 0) or 0) > 0:
            logger.info("Strategy stop (STOP_LOSS_PCT, inside the candle at the level) and protections stop "
                                                "(RISK_STOP_LOSS_PCT, at the cycle price) both on: the one that "
                                                "triggers first exits first")
        # Same engine clock also for the age of the data. With the configuration's protections
        # DataGuard comes first and, if it suspends the orders, the protections do not look.
        if risk is None:
            protection = ProtectionRisk.from_settings(cfg)
            guard = DataGuard(self._block_reason)
            risk = ChainedRisk(guard, protection) if protection is not None else guard
        self.risk: RiskManager = risk
        # The protections inside `risk` (None if off): state in /api/status and in status.json.
        self.protection: ProtectionRisk | None = find_protection(risk)
        if self.protection is not None:
            # The day's budget is computed only with at least one stop on.
            self.protection.stop_known = (self.protection.stop_loss_pct > 0 or hasattr(self.sizer, "market_view")
                                          or (self.exits is not None and self.exits.stop_loss_pct is not None))
        # Technical consensus filter (RATING_FILTER; None if off). Outside the risk chain:
        # run_cycle calls it last, only for a BUY that would go out (after the candle quality
        # block and the wait for the crossover), so it downloads nothing when the BUY would not go out anyway.
        # Its data: a separate fetcher (created on first use, also by /api/rating), so the bot's
        # `last_source_used` does not change; the consensus stays cached for RATING_FILTER_TTL seconds.
        mode = getattr(cfg, "rating_filter", "off") or "off"
        self.rating_filter: RatingFilter | None = (RatingFilter(mode, self._daily_rating)
                                                   if mode != "off" else None)
        self._last_rating_note: str | None = None
        self._rating_fetcher = rating_fetcher
        self._rating_fetcher_lock = threading.Lock()
        self._rating_cache: tuple | None = None       # (time of the computation, consensus)
        # Optional archive (core/state_store.py): turned on by STATE_DB_PATH at the end
        # of the constructor, only if the engine creates the paper broker itself.
        self.state_store = None
        self._state_db_off: dict | None = None     # configured but not on: why
        self.executor = Executor(self.broker)
        # Current time in UTC without a zone (like the data index): decides whether the last candle is closed.
        self.clock: Callable[[], pd.Timestamp] = clock or _utc_now
        # Last evaluation: {"key", "raw", "evaluator"}. Same key -> same signal.
        self._signal_cache: dict | None = None
        self._short_data: str | None = None      # «insufficient data» of the last cycle, for /api/status
        self._quality: dict | None = None        # candle quality of the last cycle
        self._quality_note: str | None = None
        # Block of the new BUYs for candle quality: since when it lasts, last reasons (for the log
        # level), last ERROR «for more than 2 hours» and its text for the cycle just done (tools/bot_once.py).
        self._quality_blocked_since: str | None = None
        self._quality_reasons: tuple = ()
        self._quality_alerted_at: str | None = None
        self._quality_info_at: pd.Timestamp | None = None    # last INFO «suspended» (at most one an hour)
        self._suspicious_logged_bar: str | None = None       # last anomalous candle already in the logs
        self._calendar_stale_warned = False                  # WARNING of the expired tables: only once
        self.quality_alert: str | None = None
        # Real suspension of the last cycle (data, archive, risk check), without the candle
        # quality block, which stops only the new BUYs: used by blocked_cycles of tools/bot_once.py.
        self.last_hard_block: str | None = None
        # Minimum bars that generate_signals accepts (signal_min_bars of the event-driven backtest), measured
        # once on the first data that is enough: (strategy and parameters, number).
        self._min_bars: tuple[str, int] | None = None

        self._task: asyncio.Task | None = None
        self._stop_event: asyncio.Event | None = None
        self._cycle_lock = threading.Lock()   # avoids two cycles in parallel

        self.started_at: str | None = None
        self.last_run_at: str | None = None
        self.last_error: str | None = None
        self.cycles = 0
        self.last_signal: dict | None = None
        self.last_data_info = None   # DataInfo of the last cycle (not of the backtests)
        self._buy_skip_reason: str | None = None    # because the last `_buy_quantity` gave 0
        # Order gate: called right before every order (BUY, SELL, protections'
        # stop); if it returns a reason the order does not go out and the reason goes in signal["skipped"].
        # On the backup server it is StandbyRelay.gate (connected by main.py's lifespan); elsewhere None.
        self.order_gate: Callable[[], str | None] | None = None
        # Emergency switch (the «kill_switch»): a state field, not an
        # environment variable. With True no new BUYs; the relay's take and release do not touch it.
        self.kill_switch = False
        # Order approval from Telegram: None with BOT_MODE=auto (the cycle does not change by a byte).
        # `notify(text, buttons=None) -> bool` is connected by main.py (core/telegram_bot.py); None = Telegram off.
        self.approvals: Approvals | None = (Approvals(int(cfg.approval_ttl_minutes))
                                            if getattr(cfg, "bot_mode", "auto") == "approval" else None)
        self.notify: Callable[..., bool] | None = None
        self._last_error_notified: str | None = None   # last cycle error already notified on Telegram
        self._data_bad_notified = False                # unreliable data already notified (and then good again)
        self._no_telegram_logged = False
        self._repropose_rule: str | None = None        # /repropose: new fixed name for the preparation
        self._exit_wants_sell = False                  # strategy exit waiting for approval, this cycle
        # ENTRY_AFTER_NEW_CROSS: True until, after the start, a signal at 0 has been seen (no BUY until then).
        self._await_cross = bool(getattr(cfg, "entry_after_new_cross", False))
        self._last_risk_note: str | None = None     # last protections note (for the log level)
        # The bot's series must not be evicted from the cache by the dashboard's backtests.
        if hasattr(self.fetcher, "pin"):
            self.fetcher.pin(self.symbol, cfg.data_period, cfg.data_interval)
        self.signal_history: deque[dict] = deque(maxlen=200)
        # One row per cycle on real data (not with the fallback mock series): /api/bot/equity.
        self.equity_history: deque[dict] = deque(maxlen=EQUITY_HISTORY_MAX)
        self._months_cache: tuple | None = None        # (key, monotonic instant, response) of equity_months
        self._months_lock = threading.Lock()           # only one read of the months at a time
        path = str(getattr(cfg, "state_db_path", "") or "").strip()
        if path and broker is None:
            # A broker passed in from outside (tools/bot_once.py, tests) has its state elsewhere.
            self._open_state_store(path)
        # Trades, profit, daily returns and fitness for the API: read-only.
        self.results = BotResults(self)

    # ------------------------------------------------------- Archive
    def _open_state_store(self, path: str) -> None:
        """
        Opens the archive and, if it contains a snapshot, resumes account (reconciled with
        `PaperBroker.from_state`), signals, cycles, rejection memory and protections. An unreadable
        archive is never replaced with a new account: the engine starts, but with the orders
        suspended (`_store_block`) and without writing to the file. Only with the paper broker.
        """
        if not isinstance(self.broker, PaperBroker):
            reason = f"STATE_DB_PATH only applies with the paper broker (BROKER={self.cfg.broker!r}): archive off"
            self._state_db_off = {"enabled": False, "path": os.path.basename(path), "reason": reason}
            logger.warning("%s", reason)
            return
        from core.state_store import StateStore, StateStoreError   # sqlite3 only with the archive on

        store = StateStore(path)
        self.state_store = store
        try:
            store.open()
            snap = store.load()
            if snap is None:
                logger.info("New archive %s: starting from the initial account and writing it at every cycle.", store.name)
                return
            broker = PaperBroker.from_state(snap["broker_state"])
            broker.set_costs(fee_bps=self.cfg.fee_bps, slippage_bps=self.cfg.slippage_bps)
            rejection = snap["last_rejection"]
            uncertain = parse_uncertain_symbols(snap["uncertain_symbols"])
            approvals_state = snap.get("approvals")
        except (StateStoreError, ValueError, TypeError, KeyError) as exc:
            # Unreadable, empty without being new, in use by another process, missing folder.
            store.suspended = (f"archive {store.name} not usable, orders suspended (the file stays as it is and "
                                                              f"it does not restart from a new account): {type(exc).__name__}: {store.public(exc)}")
            store.close()
            logger.error("%s", store.suspended)
            return
        self.broker = self.executor.broker = broker
        self.executor.last_rejection = tuple(rejection) if rejection else None
        self.executor.uncertain_symbols = uncertain          # the blocked symbols stay blocked
        self.kill_switch = bool(snap["kill_switch"])         # and the kill_switch stays on
        if self.approvals is not None:
            self._restore_approvals(approvals_state)
        self.signal_history.extend(snap["signal_history"])
        self.last_signal = snap["last_signal"]
        self.cycles = snap["cycles"]
        if self.protection is not None and snap["risk_state"] is not None:
            try:
                self.protection.load_state(snap["risk_state"])
            except ValueError as exc:      # as in bot_once: the protections restart from zero
                note = f"risk_state of the archive unreadable ({exc}): the protections restart from zero"
                self.protection.last_note = note        # visible in /api/status["risk"]
                logger.warning("Archive %s: %s.", store.name, note)
        store.loaded, store.loaded_cycles = True, snap["cycles"]
        logger.info("Archive %s loaded: %d cycles, %d orders executed.", store.name, self.cycles, len(broker.orders))

    def flatten(self, timeout: float = 60.0, command_id: str | None = None) -> dict:
        """
        «Close everything and stop» (POST /api/bot/flatten): kill_switch = True (saved before the
        sale), then with the cycle's lock (waiting at most `timeout` seconds) it sells the whole position at the
        price of the last cycle with reason `manual_flatten` and saves again. The order's fixed name is tied to the
        command (`command_id`: the Idempotency-Key, or the command's time if missing), not to the candle: two «Close
        everything» at different moments on the same candle are not mistaken for the same order. It does not stop the loop: the
        caller does. Returns {order, skipped, busy, saved, kill_switch}: `busy` if a cycle held the lock (no
        sale, but the kill_switch stays active); `skipped` is the reason if nothing was sold.
        """
        self.kill_switch = True
        logger.warning("Close everything and stop on %s: kill_switch active, no new BUY until Resume is pressed.",
                       self.symbol)
        if self.approvals is not None:
            for item in self.approvals.cancel_all():
                self._notify(f"Proposal {item.side} {item.symbol} canceled: Close everything and stop")
        self._save_controls()
        if not self._cycle_lock.acquire(timeout=timeout):
            logger.error("Close everything and stop on %s: a cycle is still running after %.0f s, position not sold "
                                                  "(kill_switch active).", self.symbol, timeout)
            return {"order": None, "skipped": "a cycle is still running: position not sold, try again",
                    "busy": True, "saved": False, "kill_switch": True}
        try:
            order, skipped = None, None
            position = self.broker.get_position(self.symbol)
            if not position or position <= 0:
                skipped = f"no position to sell on {self.symbol}"
            else:
                skipped = self._gate_reason()
            if skipped is None:
                last = getattr(self.broker, "last_prices", {}).get(self.symbol)
                if last is None and isinstance(self.last_signal, dict):
                    last = self.last_signal.get("close")
                if not (isinstance(last, (int, float)) and last > 0):
                    skipped = f"price of the last cycle not available for {self.symbol}: position not sold"
                else:
                    stamp = (self.last_signal or {}).get("timestamp") if isinstance(self.last_signal, dict) else None
                    stamp = stamp or _now()[:16]
                    command = command_id or datetime.now(timezone.utc).strftime("%H%M%S%f")
                    order, skipped = self.executor.send(
                        OrderIntent(self.symbol, "SELL", position, float(last), MANUAL_FLATTEN_REASON),
                        client_id=make_client_id(stamp, self.symbol, "SELL", f"{MANUAL_FLATTEN_REASON}-{command}"),
                        since=_now())
                    if order is not None and order.status == STATUS_FILLED and self.exits is not None:
                        self.exits.flat()
            if order is not None:
                self._notify_order(order, "Close everything and stop")
                logger.warning("Close everything and stop on %s: %s %s executed at %.4f (%s)", self.symbol, order.side,
                               order.quantity, order.price, order.status)
            elif skipped:
                logger.warning("Close everything and stop on %s: no sale (%s)", self.symbol, skipped)
        finally:
            self._cycle_lock.release()
        saved = self._save_controls()
        return {"order": order.to_dict() if order is not None else None, "skipped": skipped, "busy": False,
                "saved": saved, "kill_switch": True}

    def resume_buys(self) -> dict:
        """«Resume» (POST /api/bot/resume): removes the kill_switch. It does not restart the bot."""
        was = self.kill_switch
        self.kill_switch = False
        logger.warning("Resume on %s: kill_switch cleared (was %s), new BUYs become possible again from the next "
                                              "cycle; the bot was not restarted.", self.symbol, "active" if was else "already off")
        return {"kill_switch": False, "was_active": was, "saved": self._save_controls()}

    def unblock(self, symbol: str) -> dict:
        """
        Removes `symbol` from `uncertain_symbols` (POST /api/bot/unblock) and saves at once in the archive.
        `KeyError` if it is not blocked. The block is removed only by hand: no automatic resolution.
        """
        blocked = self.executor.uncertain_symbols.pop(symbol)
        logger.warning("Symbol %s unblocked by hand (order %s with uncertain outcome): new orders possible again.",
                       symbol, blocked.get("client_id"))
        saved = self._save_controls()
        return {"symbol": symbol, "uncertain_symbols": self.controls_status()["uncertain_symbols"],
                "saved": saved, "detail": f"{symbol} unblocked: new orders are possible again"}

    def _save_controls(self) -> bool:
        """
        Saves at once in the archive, outside a cycle, the emergency commands' fields (and the account with the new
        orders). True if saved; False with the archive off or suspended, or if the write fails (error in
        `state_db.last_error` and in the logs, as for the cycles).
        """
        store = self.state_store
        if store is None or store.suspended:
            return False
        try:
            state = self.broker.to_state()
            PaperBroker.from_state(json.loads(json.dumps(state)))
            store.record_controls(broker_state=state, kill_switch=self.kill_switch,
                                  uncertain_symbols=self.controls_status()["uncertain_symbols"],
                                  **self._approvals_kwargs())
        except Exception as exc:
            store.failed(exc)
            logger.error("Archive %s: writing the commands failed: %s", store.name, store.last_error)
            return False
        return True

    @property
    def store_block(self) -> str | None:
        """
        Reason to suspend the orders given by the archive (unreadable, deleted, in use by another
        process), or None. Used by the cycle, /api/status and /api/data-health.
        """
        return self.state_store.suspended if self.state_store is not None else None

    @property
    def _store_block(self) -> str | None:
        return self.store_block

    def _archive(self, signal: dict, info) -> None:
        """
        Writes the cycle to the archive, if on: one transaction. An error does not stop the cycle:
        it goes to the logs (ERROR) and to /api/status["state_db"]. The account state is saved only if it
        reloads (as in bot_once): otherwise the last good one stays.
        """
        store = self.state_store
        if store is None or store.suspended:
            return
        try:
            state = self.broker.to_state()
            PaperBroker.from_state(json.loads(json.dumps(state)))
            store.record_cycle(
                broker_state=state, signal=signal, signal_history=list(self.signal_history),
                risk_state=self.protection.to_state() if self.protection is not None else None,
                last_rejection=self.executor.last_rejection, cycles=self.cycles, symbol=self.symbol,
                account=self.broker.get_account(), equity_row=not bool(getattr(info, "mock_fallback", False)),
                kill_switch=self.kill_switch, uncertain_symbols=self.controls_status()["uncertain_symbols"],
                **self._approvals_kwargs())
        except Exception as exc:
            store.failed(exc)
            logger.error("Archive %s: writing the cycle failed (the cycle stays valid): %s",
                         store.name, store.last_error)
            if store.suspended:
                logger.error("%s", store.suspended)

    # ------------------------------------------------------------ State
    @property
    def _last_rejection(self) -> tuple | None:
        """(side, quantity, cash) of the last rejected BUY: the memory belongs to the `Executor`."""
        return self.executor.last_rejection

    @_last_rejection.setter
    def _last_rejection(self, value: tuple | None) -> None:
        self.executor.last_rejection = value

    def controls_status(self) -> dict:
        """Emergency commands' fields for /api/status and status.json; `status()` does not change."""
        return {"kill_switch": bool(self.kill_switch),
                "uncertain_symbols": [{"symbol": sym, **info}
                                      for sym, info in sorted(self.executor.uncertain_symbols.items())]}

    @property
    def is_running(self) -> bool:
        return self._task is not None and not self._task.done()

    def status(self) -> dict:
        try:
            account = self.broker.get_account()
        except NotImplementedError:
            account = {"broker": self.broker.name, "detail": "account not available (placeholder)"}
        if self.store_block and self.state_store is not None and not self.state_store.loaded \
                and self.state_store.writes == 0:
            # Archive unreadable at startup: the in-memory account is new and not the real one; better
            # to say so than to show 10,000 as if it were the balance.
            account = {"broker": self.broker.name,
                       "detail": f"account not available: {self.store_block}", "archive_suspended": True}
        params = self.strategy.params
        strategy_params = dataclasses.asdict(params) if dataclasses.is_dataclass(params) else dict(vars(params))
        if self.exits is not None and not self._exits_loaded:
            self._load_exits()      # before the first cycle (BOT_ENABLED=false, restart): the saved state
        return {
            "running": self.is_running,
            "symbol": self.symbol,
            "strategy": self.strategy.name,
            "params": {
                # Windows of the moving-average crossover; None for a strategy that does not have them (RSI/MACD).
                "short_window": getattr(params, "short_window", None),
                "long_window": getattr(params, "long_window", None),
                # Costs the broker really applies (normally those of the configuration).
                "fee_bps": getattr(self.broker, "fee_bps", self.strategy.params.fee_bps),
                "slippage_bps": getattr(self.broker, "slippage_bps", self.cfg.slippage_bps),
                # The rest of the configuration, with the parameter names of /api/backtest:
                # the dashboard can redo the backtest «with the bot's configuration».
                "initial_capital": self.cfg.initial_capital,
                # Share the bot really invests: POSITION_SIZE_PCT limited to [0, 100] as in
                # PercentOfCashSizer (NaN = 0: the bot does not buy). With the raw value (150)
                # the params passed to /api/backtest would give 422.
                "position_size_pct": _share_pct(self.cfg.position_size_pct),
                # Fixed quantity for each BUY (TRADE_QUANTITY) if the bot uses it, otherwise 0:
                # same rule as sizer_from_settings (> 0; values ≤ 0 do not activate it, the non-
                # finite ones are rejected by Settings at startup).
                "trade_quantity": _fixed_quantity(self.cfg.trade_quantity),
                # Sizing used: percent, fixed or volatility, with the rule of
                # sizer_from_settings, and the fixed-risk parameters (SIZER_*), names of /api/backtest.
                "sizer": _sizer_name(self.cfg),
                "risk_pct": float(getattr(self.cfg, "sizer_risk_pct", 1.0)),
                "atr_mult": float(getattr(self.cfg, "sizer_atr_mult", 2.0)),
                "atr_window": int(getattr(self.cfg, "sizer_atr_window", 14)),
                "interval": self.cfg.data_interval,
                "period": self.data_period,
            },
            "data_source": self.cfg.data_source,
            "data_interval": self.cfg.data_interval,
            "data_period": self.cfg.data_period,
            "last_data_source_used": self.fetcher.last_source_used,
            "data": self._data_status(),
            "loop_interval_seconds": self.cfg.loop_interval_seconds,
            "started_at": self.started_at,
            "last_run_at": self.last_run_at,
            "cycles": self.cycles,
            "last_signal": self.last_signal,
            "last_error": self.last_error,
            "account": account,
            # All the strategy's parameters, whatever it is (RSI/MACD included).
            "strategy_params": json.loads(json.dumps(strategy_params, default=str)),
            # Protections and archive: None if off.
            "risk": self.protection.status() if self.protection is not None else None,
            # Technical consensus filter: None if off.
            "rating_filter": self.rating_filter.status() if self.rating_filter is not None else None,
            # Strategy exits in the bot: None with the stops off.
            "strategy_exits": self.exits.status() if self.exits is not None else None,
            "state_db": (self.state_store.status() if self.state_store is not None else self._state_db_off),
            # Bot rules: file, SHA-256 fingerprint and, for each key, value in use and source
            # (default, file, environment). None if the configuration does not know them.
            "rules": self.cfg.rules_status() if hasattr(self.cfg, "rules_status") else None,
        }

    # ------------------------------------------------------- One cycle
    def run_cycle(self) -> dict:
        """
        Runs a single cycle (synchronous):
            1. downloads the latest data
            2. computes the signal and makes a `Target` of it (1 -> long, 0 -> flat)
            3. the `RiskManager` can stop the orders (fallback or old data; an unreadable
               archive also suspends them) and, with the protections on, remove a BUY or ask for
               the exit with a note (pause, bot stop), without suspending the orders
            4. the `Sizer` sizes the purchase, the `Executor` sends the order
            5. records the outcome in the signal dictionary

        The signal's *state* is compared with the real position (instead of
        reacting only to the crossover event): it is more robust to restarts of the
        service (deploys and container restarts).
        """
        if not self._cycle_lock.acquire(blocking=False):
            raise CycleBusy("A cycle is already running.")
        try:
            self._exit_wants_sell = False
            self.expire_approvals()
            data, info = self.fetcher.get_ohlcv_with_info(
                self.symbol, self.cfg.data_period, self.cfg.data_interval
            )
            data = _check_index(data)
            info = _naive_info(info)
            price = float(data["close"].iloc[-1])  # last available price
            if not (math.isfinite(price) and price > 0):
                # Cycle error, before valuing the account or sending orders: a price of 0 or
                # NaN in `last_prices` would make the saved state no longer loadable.
                raise ValueError(f"Invalid last bar price for {self.symbol}: {price!r} "
                                                                  "(a finite number greater than 0 was expected)")

            # The signal is computed only on closed candles: the candle being
            # formed is discarded whatever the interval, and a candle already evaluated with the
            # same strategy is not recomputed. Price, risk and orders are, at every cycle.
            closed, short = self.data_readiness(data, info)
            quality = self.candle_quality(data, closed, info.source)
            quality_block = self.quality_block(quality)
            if not short:
                signal_key = self._signal_key(closed, info)
                try:
                    signal, reused = self._evaluate(closed, signal_key)
                except ValueError:
                    # The strategy wants more bars than its warm-up (RSI/MACD): the minimum is measured,
                    # and if there are too few it is «insufficient data», as in the backtest.
                    short = self._short_after_rejection(data, closed)
                    if short is None:
                        raise
            if short:
                # Without enough closed candles no signal and no orders: the reason goes in
                # `orders_blocked` (and so in blocked_cycles and in /api/status).
                signal_key, reused = None, False
                signal = {"timestamp": closed.index[-1].isoformat() if len(closed) else None,
                          "close": round(float(closed["close"].iloc[-1]), 4) if len(closed) else None,
                          "signal": None, "action": "HOLD"}
            signal["signal_bar_close"] = signal["close"]
            signal["close"] = round(price, 4)

            # The account is valued only at real prices: with the fallback mock series
            # the equity would jump (BTC at ~100 instead of tens of thousands).
            if isinstance(self.broker, PaperBroker) and not info.mock_fallback:
                self.broker.mark_price(self.symbol, price)

            position = self.broker.get_position(self.symbol)
            exit_order, exit_fired, exit_skip = None, None, None
            wait = self.exits_wait(quality)       # anomalous candle + DATA_QUALITY_BLOCK: the signal exit waits; the scan skips the suspect candle
            if self.exits is not None:
                # Strategy exits on the closed candles, before the risk check (which then sees the
                # position already closed): only with real data and orders not suspended; quality and «insufficient data» no.
                position, exit_order, exit_fired, exit_skip = self._strategy_exits(closed, info, position)
            target = target_from_signal(self.symbol, signal["signal"]) if signal["signal"] in (0, 1) else None
            # Fallback data (mock instead of Yahoo) or old: the signal is computed
            # but no orders are sent. The protections see
            # candle, equity and entry price; they do not suspend the orders, they write a note.
            if self.rating_filter is not None:
                self.rating_filter.last_check = None   # outcome of the filter only if it evaluates in this cycle
            context = self._risk_context(info, price, position, closed)
            decision = self.risk.review(target, context)
            # Invalid candles (DATA_QUALITY_BLOCK): only the new BUYs are suspended, exits (SELL, stop) pass.
            hard_block = "; ".join(r for r in (short, self._store_block, decision.blocked) if r) or None
            self.last_hard_block = hard_block
            blocked = "; ".join(r for r in (short, self._store_block, quality_block, decision.blocked) if r) or None
            if signal["signal"] == 0 and not info.mock_fallback and not hard_block \
                    and not (quality.get("window") or {}).get("suspicious_bar"):
                # From here a signal at 1 is a new crossover: only with real data and orders not suspended (the candle
                # quality block suspends only the new BUYs: it does not count here).
                self._await_cross = False
                if self.exits is not None:
                    self.exits.signal_flat()           # strategy exit: re-entry possible again
            # BUY due and removed by the protections (pause, no re-entry after the stop): «skipped» with the note,
            # as in the event-driven backtest (backtest/event_driven.py), not a block of the orders.
            risk_skip = decision.note if (decision.target is None and decision.note and target is not None
                                          and target.weight > 0 and position <= 0) else None
            target = None if short else decision.target
            if self.approvals is not None:
                # A dropped proposal (expired or «Leave it») is made again only if the signal changes side.
                wanted = None
                if self._exit_wants_sell:
                    wanted = "SELL"
                elif target is not None and target.weight > 0 and position <= 0:
                    wanted = "BUY"
                elif target is not None and target.weight == 0 and position > 0:
                    wanted = "SELL"
                self.approvals.sync_declined(self.symbol, wanted)
            if self.notify is not None:
                self._notify_data_trust(decision.blocked)
            if decision.note:
                # WARNING when the note changes (pause started, stop), INFO when it repeats at every cycle.
                level = logger.warning if decision.note != self._last_risk_note else logger.info
                level("Protections on %s: %s", self.symbol, decision.note)
            self._last_risk_note = decision.note
            # Only after the check: if the provenance cannot be read, /api/status stays on the last good one.
            self.last_data_info = info
            self._short_data = short
            self._quality = quality
            self._track_quality_block(quality, hard_block)
            order = exit_order  # strategy exit of this cycle (at most one order per cycle)
            skipped = exit_skip  # BUY due but not sent (or exit waiting): the reason goes in the signal
            rating_note = None  # BUY denied by the consensus filter (RATING_FILTER)
            budget_note = None  # day's loss budget: quantity reduced, BUY skipped or without a stop
            if hard_block:
                # The block of only the new BUYs for candle quality has its own log (_track_quality_block).
                logger.warning("Orders suspended on %s: %s", self.symbol, blocked)
            if hard_block:
                pass
            elif target is not None and target.weight > 0 and position <= 0 and self.kill_switch:
                skipped = KILL_SWITCH_TEXT             # BUY only: SELL, protections' stop and exits pass
                logger.info("%s", skipped)
            elif target is not None and target.weight > 0 and position <= 0 and quality_block:
                pass                                   # new BUY suspended: the reason is in orders_blocked
            elif target is not None and target.weight > 0 and position <= 0 and self.exits is not None \
                    and self.exits.stopped:
                # After a strategy exit: no re-entry with the signal still at 1.
                skipped = self.exits.reentry_text()
                logger.info("%s", skipped)
            elif target is not None and target.weight > 0 and position <= 0 and self._await_cross:
                skipped = ("BUY not sent: after startup it enters only after a new cross from 0 to 1 "
                                                      "(ENTRY_AFTER_NEW_CROSS)")
                logger.info("%s", skipped)
            elif target is not None and target.weight > 0 and position <= 0 and \
                    (rating_note := self._rating_review(target, context)) is not None:
                skipped = rating_note                  # consensus filter, last: no BUY
            elif target is not None and target.weight > 0 and position <= 0:
                # Volatility of the signal candle (last closed, never the one being formed), only for a
                # sizer that uses it (SIZER=volatility): the others do not compute it.
                market = self.sizer.market_view(closed) if hasattr(self.sizer, "market_view") else None
                sizing = self._size_buy(price, target, position, market)
                sizing, budget_note = self._daily_budget(sizing, price, market)
                if sizing.intent is not None:
                    # Same BUY already rejected with the same cash and a price no lower: not
                    # repeating it at every cycle.
                    key = self.executor.rejection_key(sizing.intent)
                    skipped = self.executor.repeated(sizing.intent, key) or self._gate_reason()
                    if skipped is None and self.approvals is not None:
                        # BOT_MODE=approval: order prepared and proposed on Telegram, not sent.
                        skipped = self._prepare_approval(
                            sizing.intent, bar=closed.index[-1], reason=sizing.intent.reason,
                            client_id=make_client_id(closed.index[-1], self.symbol, "BUY", self._approval_rule()))
                    elif skipped is None:
                        # Rejected: it stays among the broker's rejected and in the Executor's memory.
                        # Fixed name of the order: the signal's closed candle, not the cycle's time.
                        sent, skipped = self.executor.send(
                            sizing.intent, key=key, since=_now(),
                            client_id=make_client_id(closed.index[-1], self.symbol, "BUY", self.strategy.name))
                        if sent is not None:
                            order = sent
                        if self.exits is not None and sent is not None and sent.status == STATUS_FILLED:
                            self.exits.open_trade(entry_bar=pd.Timestamp(data.index[-1]).isoformat(),
                                                  entry_price=sent.price, order_id=sent.id)
                else:
                    skipped = sizing.skipped or f"BUY skipped: zero quantity for {self.symbol}"
                    logger.warning("%s", skipped)
            elif target is not None and target.weight == 0 and position > 0 and wait \
                    and target.reason in _SIGNAL_EXIT_REASONS:
                skipped = quality_block               # signal exit postponed to the next candle
                logger.info("%s", skipped)
            elif target is not None and target.weight == 0 and position > 0:
                skipped = self._gate_reason()
                if skipped is None and self.approvals is not None and not self._protection_exit(target):
                    # Strategy sale: asks for approval; the protections' exits go out by themselves.
                    intent = exit_intent(target, position, price)
                    skipped = self._prepare_approval(
                        intent, bar=closed.index[-1], reason=intent.reason,
                        client_id=make_client_id(closed.index[-1], self.symbol, "SELL", self._approval_rule()))
                elif skipped is None:
                    sent, skipped = self.executor.send(
                        exit_intent(target, position, price), since=_now(),
                        client_id=make_client_id(closed.index[-1], self.symbol, "SELL", self.strategy.name))
                    if sent is not None:
                        order = sent
                    if self.exits is not None and sent is not None and sent.status == STATUS_FILLED:
                        self.exits.flat()

            if order is not None and self.notify is not None:
                self._notify_order(order)
            if skipped is None and not blocked and risk_skip:
                skipped = risk_skip
            # `crossover` = event on the last bar; `action` = what the bot really did.
            signal["crossover"] = signal["action"]
            signal["action"] = order.side if order and order.status == STATUS_FILLED else "HOLD"
            signal["order"] = order.to_dict() if order else None
            signal["skipped"] = skipped
            signal["data_source"] = info.source
            signal["orders_blocked"] = blocked
            signal["evaluated_at"] = _now()
            signal["signal_key"] = signal_key
            signal["signal_reused"] = reused
            if self.protection is not None or self.rating_filter is not None or decision.note is not None:
                # Only with the protections or the consensus filter on (or a check that writes notes):
                # without them, the signal stays the usual one.
                signal["risk_note"] = "; ".join(n for n in (decision.note, rating_note, budget_note) if n) or None
            if self.rating_filter is not None and self.rating_filter.last_check is not None:
                # The filter evaluated a due BUY in this cycle: label, balance, candle and whether it passed.
                signal["rating_filter"] = dict(self.rating_filter.last_check)
            if self.exits is not None:
                # State of the exits (survives status.json and the archive) and exit of this cycle.
                signal["strategy_exit"] = {"state": self.exits.to_state(), "fired": exit_fired}

            self.last_signal = signal
            self.signal_history.append(signal)
            self.last_run_at = signal["evaluated_at"]
            self.last_error = None
            self._last_error_notified = None
            self.cycles += 1
            self._archive(signal, info)
            self._record_equity(signal, info)
            logger.info(
                "Cycle #%d %s: close=%.2f signal=%s action=%s order=%s",
                self.cycles, self.symbol, price, signal["signal"], signal["action"],
                order.side if order else "-",
            )
            return signal
        except Exception as exc:
            self.last_error = f"{type(exc).__name__}: {exc}"
            logger.exception("Error during the trading cycle")
            self._notify_cycle_error(exc)
            raise
        finally:
            self._cycle_lock.release()

    # ------------------------------------------------ Approval from Telegram
    @staticmethod
    def _protection_exit(target) -> bool:
        """
        Exit of the protections (RISK_STOP_LOSS_PCT and, after PR #16, the daily limits): goes out without
        approval and is only notified. The strategy's STOP_LOSS_PCT/TAKE_PROFIT_PCT/TRAILING_PCT are not.
        """
        import core.pipeline as pipeline
        reasons = (RISK_STOP_REASON,) + tuple(getattr(pipeline, "RISK_DAILY_REASONS", ()))
        return target is not None and target.weight == 0 and target.reason in reasons

    def _approval_rule(self) -> str:
        """Rule of the order's fixed name: the strategy; with /repropose a new suffix (another name)."""
        return self.strategy.name + (f"-{self._repropose_rule}" if self._repropose_rule else "")

    def _notify(self, text: str, buttons: list | None = None) -> bool:
        """Message on Telegram, if configured. Never an exception; True if sent."""
        send = self.notify
        if send is None:
            return False
        try:
            return bool(send(text, buttons=buttons) if buttons else send(text))
        except Exception as exc:                  # noqa: BLE001 - the notification stops neither the cycle nor an order
            logger.warning("Telegram notification not sent (%s)", type(exc).__name__)
            return False

    def _sim_suffix(self) -> str:
        return f" ({_approval.SIMULATION_TEXT})" if isinstance(self.broker, PaperBroker) else ""

    def _notify_order(self, order, label: str | None = None) -> None:
        """Outcome of an order (executed or rejected), in all modes, if Telegram is configured."""
        if self.notify is None:
            return
        what = f"{order.side} {order.quantity:g} {order.symbol} at {order.price:.4f}"
        if order.status == STATUS_FILLED:
            text = f"Order executed: {what}"
            if getattr(order, "reason", None):
                text += f" (reason: {order.reason})"
        else:
            text = f"Order rejected by the broker: {what}: {getattr(order, 'reason', None) or order.status}"
        if label:
            text = f"{label}. {text}"
        self._notify(text + self._sim_suffix())

    def _notify_cycle_error(self, exc: BaseException) -> None:
        if self.notify is None:
            return
        text = f"{type(exc).__name__}: {exc}"
        if text == self._last_error_notified:
            return
        self._last_error_notified = text
        self._notify(f"Trading cycle error: {text[:300]}")

    def _notify_data_trust(self, blocked: str | None) -> None:
        if blocked and not self._data_bad_notified:
            self._data_bad_notified = True
            self._notify(f"Unreliable data on {self.symbol}: orders suspended ({blocked[:300]})")
        elif not blocked and self._data_bad_notified:
            self._data_bad_notified = False
            self._notify(f"Data reliable again on {self.symbol}: orders possible again")

    def _approvals_kwargs(self) -> dict:
        return {"approvals": self.approvals.to_state()} if self.approvals is not None else {}

    def _restore_approvals(self, state) -> None:
        """Waiting orders from the archive: they stay approvable if not expired; the first round closes the expired ones."""
        loaded = self.approvals.load_state(state)
        if loaded:
            logger.warning("Archive: %d orders waiting for approval resumed (none goes out by itself; "
                           "the expired ones are closed at the first round).", len(loaded))

    def _protections_text(self) -> str:
        parts = []
        if self.protection is not None:
            st = self.protection.status()
            if st["stop_loss_pct"] > 0:
                parts.append(f"stop {st['stop_loss_pct']:g}%")
            if st["max_drawdown_pct"] > 0:
                parts.append(f"maximum drawdown {st['max_drawdown_pct']:g}%")
            if st["paused"]:
                parts.append("paused")
        if self.exits is not None and self.exits.enabled:
            parts.append("the strategy's stop and target")
        if self.kill_switch:
            parts.append("kill_switch active")
        return ", ".join(parts) or "none active"

    def _account_text(self) -> str:
        try:
            account = self.broker.get_account()
            return (f"cash {float(account['cash']):.2f}, position {self.broker.get_position(self.symbol):g} "
                    f"{self.symbol}, equity {float(account['equity']):.2f}")
        except Exception:                               # noqa: BLE001 - an unreadable account does not block the proposal
            return "not available"

    def _prepare_approval(self, intent: OrderIntent, *, bar, reason: str, client_id: str) -> str:
        """
        Order sized and protected as always, but not sent: prepared as waiting (status pending_approval) and
        proposed on Telegram with two messages (details; short line with the buttons). Returns the «not sent»
        reason that goes into signal["skipped"]. Telegram does not answer or is not configured: no proposal.
        """
        ap = self.approvals
        if self.notify is None:
            if not self._no_telegram_logged:
                self._no_telegram_logged = True
                logger.error("%s", NO_TELEGRAM_TEXT)
            return NO_TELEGRAM_TEXT
        waiting = ap.waiting(intent.symbol)
        if waiting is not None:
            return f"{waiting.side} waiting for approval on Telegram ({waiting.id})"
        item = ap.prepare(symbol=intent.symbol, side=intent.side, quantity=intent.quantity,
                          bar_price=intent.reference_price, bar=pd.Timestamp(bar).isoformat(), reason=reason,
                          client_id=client_id, now=self._now(), simulation=isinstance(self.broker, PaperBroker))
        if item is None:
            return (f"{intent.side} already proposed and not confirmed: it is made again if the signal changes side or with "
                    "/repropose on Telegram")
        sent = self._notify(_approval.details_text(item, protections=self._protections_text(),
                                                   account=self._account_text()))
        sent = sent and self._notify(_approval.short_text(item), buttons=[
            (PROCEED, f"ok:{item.id}"), (DECLINE, f"no:{item.id}")])
        if not sent:
            ap.close(item.id, _approval.CANCELED)
            logger.warning("Telegram does not answer: order %s %s not proposed, no new order in approval "
                           "(positions watched and protections active)", intent.side, intent.symbol)
            return "order not proposed: Telegram does not answer, no new order in approval"
        self._save_controls()
        logger.info("Order %s %s %s prepared as waiting for approval (%s, expires %s)", intent.side, intent.quantity,
                    intent.symbol, item.id, item.expires_at)
        return f"{intent.side} waiting for approval on Telegram ({item.id})"

    def expire_approvals(self) -> None:
        """Closes the expired waiting orders with an «expired» message: no order goes out."""
        ap = self.approvals
        if ap is None:
            return
        expired = ap.expire(self._now())
        for item in expired:
            logger.info("Waiting order %s (%s %s) expired: no order", item.id, item.side, item.symbol)
            self._notify(f"Expired: {item.side} {item.symbol} not executed, no order. "
                         "/repropose to recheck the signal.")
        if expired:
            self._save_controls()

    def approve(self, approval_id: str) -> str:
        """
        «✅ Proceed»: within the expiry and only once (`claim`), rechecks protections and budget on the
        current prices; if they pass the order goes out with the same fixed name, otherwise a message with the reason.
        After the expiry or on an already closed order: no order and an «expired» answer. Returns the answer
        short answer of the button.
        """
        ap = self.approvals
        if ap is None:
            return "approvals off (BOT_MODE=auto)"
        item, why = ap.claim(approval_id, self._now())
        if why is not None:
            if item is not None:
                self._notify(f"Expired: {item.side} {item.symbol} not executed, no order.")
                self._save_controls()
            logger.info("«Proceed» on an order no longer valid (%s): no order", why)
            return why
        if not self._cycle_lock.acquire(timeout=APPROVE_LOCK_TIMEOUT):
            ap.release(item.id)
            return CYCLE_BUSY_TEXT
        try:
            status, text = self._execute_approved(item)
        except Exception as exc:                     # noqa: BLE001 - never an order half done without knowing
            logger.exception("Execution of the approved order %s failed", item.id)
            status, text = _approval.REFUSED, f"error ({type(exc).__name__}): check the logs, order not confirmed"
        finally:
            self._cycle_lock.release()
        ap.close(item.id, status)
        self._save_controls()
        if status == _approval.REFUSED:
            self._notify(f"{item.side} {item.symbol} not executed: {text}")
        return text[:180]

    def _execute_approved(self, item) -> tuple[str, str]:
        """Recheck on the current prices and send; (final status, text). With the cycle lock."""
        symbol, side = item.symbol, item.side
        data, info = self.fetcher.get_ohlcv_with_info(symbol, self.cfg.data_period, self.cfg.data_interval)
        data, info = _check_index(data), _naive_info(info)
        price = float(data["close"].iloc[-1])
        if not (math.isfinite(price) and price > 0):
            return _approval.REFUSED, f"current price not valid ({price!r})"
        if getattr(info, "mock_fallback", False):
            return _approval.REFUSED, "fallback data: order not sent"
        blocked = self._block_reason(info) or self._store_block
        if blocked:
            return _approval.REFUSED, f"orders suspended: {blocked}"
        closed, short = self.data_readiness(data, info)
        if short:
            return _approval.REFUSED, short
        if isinstance(self.broker, PaperBroker):
            self.broker.mark_price(symbol, price)
        position = self.broker.get_position(symbol)
        if side == "BUY":
            if self.kill_switch:
                return _approval.REFUSED, KILL_SWITCH_TEXT
            quality = self.quality_block(self.candle_quality(data, closed))
            if quality:
                return _approval.REFUSED, quality
            if position > 0:
                return _approval.REFUSED, f"position already open on {symbol}: BUY no longer valid"
            quantity = item.quantity
        else:
            if position <= 0:
                return _approval.REFUSED, f"no position to sell on {symbol}: SELL no longer valid"
            quantity = min(item.quantity, position)
        if self.protection is not None:
            # Only the protections, on a copy: the review updates the state (peak, pause) and must not be done twice.
            target = Target(symbol, 1.0 if side == "BUY" else 0.0, "signal" if side == "BUY" else item.reason)
            decision = copy.deepcopy(self.protection).review(target, self._risk_context(info, price, position, closed))
            if decision.target is None:
                return _approval.REFUSED, decision.note or "blocked by the protections"
        if side == "BUY":
            cash = self.executor.cash()
            if cash is None:
                return _approval.REFUSED, "cash not available"
            fee = float(getattr(self.broker, "fee_bps", self.strategy.params.fee_bps))
            fill = price * (1 + float(getattr(self.broker, "slippage_bps", self.cfg.slippage_bps)) / 10_000)
            if _fit(quantity, fill, fee, cash) < quantity:
                return _approval.REFUSED, (f"insufficient budget: {quantity:g} {symbol} at {fill:.4f} (fee {fee:g} "
                                           f"bps) do not fit in {cash:.2f} of cash")
        gate = self._gate_reason()
        if gate:
            return _approval.REFUSED, gate
        reason = item.reason if item.reason in ("signal",) + tuple(_ORDER_REASONS) else "signal"
        order, skipped = self.executor.send(OrderIntent(symbol, side, quantity, price, reason),
                                            client_id=item.client_id, since=_now())
        if order is None:
            return _approval.REFUSED, skipped or "order not sent"
        self._notify_order(order, "Approved")
        if order.status != STATUS_FILLED:
            return _approval.REJECTED, f"rejected by the broker: {order.reason or order.status}"
        if self.exits is not None:
            if side == "BUY":
                self.exits.open_trade(entry_bar=pd.Timestamp(data.index[-1]).isoformat(), entry_price=order.price,
                                      order_id=order.id)
            else:
                scan = self.exits.scan(closed) if reason in BOT_EXIT_REASONS else None
                if scan is not None and scan.hit is not None:
                    self.exits.commit_exit(scan, order)
                else:
                    self.exits.flat()
        return _approval.SENT, f"executed: {order.side} {order.quantity:g} {symbol} at {order.price:.4f}"

    def decline(self, approval_id: str) -> str:
        """«❌ Leave it»: order canceled; the same proposal is not made again until the signal changes side."""
        ap = self.approvals
        item = ap.decline(approval_id) if ap is not None else None
        if item is None:
            return _approval.EXPIRED_TEXT
        logger.info("Waiting order %s (%s %s) canceled by the user", item.id, item.side, item.symbol)
        self._save_controls()
        return "canceled"

    def repropose(self) -> str:
        """
        /repropose: rechecks the signal on the current prices (one cycle) and, if it still holds, goes round again with a
        new preparation and a new fixed name; the dropped proposal becomes possible again.
        """
        ap = self.approvals
        if ap is None:
            return "approvals off (BOT_MODE=auto)"
        if ap.waiting(self.symbol) is not None:
            return "there is already a waiting order: tap it or wait for the expiry"
        ap.forget_declined(self.symbol)
        self._repropose_rule = "rep" + datetime.now(timezone.utc).strftime("%H%M%S%f")
        try:
            signal = self.run_cycle()
        except CycleBusy:
            return "cycle running, try again shortly"
        except Exception as exc:                     # noqa: BLE001
            return f"cycle error ({type(exc).__name__}): see the logs"
        finally:
            self._repropose_rule = None
        if ap.waiting(self.symbol) is not None:
            return "Signal still valid: new proposal sent."
        return f"Nothing to repropose: {signal.get('skipped') or 'the signal does not ask for an order'}"

    def approval_status(self) -> dict | None:
        """For /api/status["approval"]: mode, expiry and waiting orders; None with BOT_MODE=auto."""
        ap = self.approvals
        if ap is None:
            return None
        return {"mode": "approval", "ttl_minutes": ap.ttl_minutes, "pending": ap.snapshot()}

    def approval_text(self) -> str:
        """Answer of /status."""
        ap = self.approvals
        lines = [f"Mode: {'approval' if ap is not None else 'auto'}{self._sim_suffix()}",
                 f"Symbol: {self.symbol}, position {self.broker.get_position(self.symbol):g}",
                 f"kill_switch: {'active' if self.kill_switch else 'off'}",
                 f"Bot: {'running' if self.is_running else 'stopped'}"]
        if ap is not None:
            pend = ap.snapshot()
            lines.append("Waiting: " + ("; ".join(f"{p['side']} {p['quantity']:g} {p['symbol']} ({p['id']}, "
                                                    f"expires {p['expires_at'][11:16]} UTC)" for p in pend)
                                          if pend else "none"))
        return "\n".join(lines)

    # ------------------------------------------------ Candle quality
    def candle_quality(self, data, closed=None, source=None) -> dict:
        """
        Candle quality: `validate_ohlcv` on the whole downloaded series (information
        only) plus `block` (DATA_QUALITY_BLOCK), `window`, the check of the candles that decide the
        orders (the last `bars_needed` closed ones, the signal's, plus the cycle's price bar) with
        `window.recent_gaps` (gaps of the last hour on the whole series, `utils.candle_checks.recent_gaps`),
        `block_reasons` and `blocked_since`. With the symbol's exchange calendar.

        Only with DATA_QUALITY_BLOCK are the new BUYs suspended, for errors inside `window` ("candle_errors") or
        for recent gaps ("recent_gaps"); an old broken candle or gap stays a warning. It does not touch the
        block's state (/api/data-health also calls it): `blocked_since` is the current one or now, and only the cycle
        updates it (`_track_quality_block`). With `source` = `alpaca-iex` intraday gaps are
        warnings of their own («minutes without trades on IEX») and do not enter `block_reasons` (no `recent_gaps`). Only the logs' memory changes: `_quality_note` (WARNING
        or INFO of the errors) and `_calendar_stale_warned` (the expired tables' WARNING, only once). A
        check that fails neither stops the cycle nor suspends the orders: empty quality dictionary with `ok` None and `error`.
        """
        block = bool(getattr(self.cfg, "data_quality_block", False))
        market = infer_market(self.symbol)
        interval = self.cfg.data_interval
        try:
            out = validate_ohlcv(data, interval, market, symbol=self.symbol, source=source)
            tail = closed.iloc[-self.bars_needed:] if closed is not None and len(closed) else data.iloc[:0]
            last = data.iloc[-1:]
            span = pd.concat([tail, last]) if not len(last) or last.index[0] not in tail.index else tail
            win = validate_ohlcv(span, interval, market, symbol=self.symbol, source=source)
            recent = recent_gaps(data, interval, market, symbol=self.symbol)
        except Exception as exc:
            logger.error("Candle quality check failed: %s: %s", type(exc).__name__, exc)
            return {**report_skeleton(interval, market), "block": block,
                    "error": f"{type(exc).__name__}: {str(exc)[:200]}",
                    "window": {"bars": None, "ok": None, "errors": [], "recent_gaps": None, "suspicious_bar": None},
                    "block_reasons": [], "blocked_since": None}
        self._warn_stale_calendar(out.get("calendar"), data)
        out["block"] = block
        out["window"] = {"bars": win["bars"], "ok": win["ok"], "errors": win["errors"], "recent_gaps": recent}
        reasons = []
        if block and win["ok"] is False:
            reasons.append("candle_errors")
        iex_gaps = source == _data_fetcher.ALPACA_SOURCE and candle_duration(interval) < pd.Timedelta(days=1)
        if block and recent.get("gaps") and not iex_gaps:
            reasons.append("recent_gaps")
        out["window"]["suspicious_bar"] = self._suspicious_last_bar(out, closed)
        if out["window"]["suspicious_bar"]:
            reasons.append("suspicious_bar")        # always, even with DATA_QUALITY_BLOCK off
        out["block_reasons"] = reasons
        out["blocked_since"] = (self._quality_blocked_since or _utc_iso(self._now())) if reasons else None
        note = "; ".join(out["errors"]) or None
        if note:
            # WARNING when the problem changes, INFO when it repeats at every cycle (like the protections).
            level = logger.warning if note != self._quality_note else logger.info
            level("Invalid candles for %s: %s%s", self.symbol, note,
                  " (new BUYs suspended: DATA_QUALITY_BLOCK)" if block and not win["ok"] else "")
        self._quality_note = note
        return out

    @staticmethod
    def quality_block(quality: dict | None) -> str | None:
        """
        Reason to suspend the new BUYs: only with DATA_QUALITY_BLOCK, for errors in the candles that
        decide the orders (`window`) and for gaps in the last hour (`window.recent_gaps`), joined with «; ».
        Exits pass all the same. A dictionary without `block_reasons` (older format) counts only for the errors.
        """
        if not quality:
            return None
        block = bool(quality.get("block"))
        window = quality.get("window") or {}
        reasons = quality.get("block_reasons")
        if reasons is None:
            reasons = ["candle_errors"] if block and window.get("ok") is False else []
        if not block:
            reasons = [r for r in reasons if r == "suspicious_bar"]    # the anomalous candle counts even without the block
        texts = []
        if "candle_errors" in reasons:
            texts.append(f"invalid candles among the {window.get('bars')} that decide the orders: "
                                                  f"{'; '.join(window.get('errors') or [])}: no new BUY (DATA_QUALITY_BLOCK; exits go through)")
        if "recent_gaps" in reasons:
            recent = window.get("recent_gaps") or {}
            last = recent.get("last") or {}
            texts.append(RECENT_GAPS_BLOCK_TEXT.format(n=recent.get("gaps"), start=last.get("from"), end=last.get("to")))
        if "suspicious_bar" in reasons:
            texts.append(SUSPICIOUS_BAR_BLOCK_TEXT.format(bar=window.get("suspicious_bar"))
                         + (SUSPICIOUS_BAR_EXITS_TEXT if block else ""))
        return "; ".join(texts) or None

    def _warn_stale_calendar(self, calendar: dict | None, data) -> None:
        """WARNING, only once, when the data exceed the last year of the holiday tables."""
        through = (calendar or {}).get("holidays_through")
        if self._calendar_stale_warned or not through or not len(data):
            return
        year = pd.Timestamp(data.index[-1]).year
        if year > int(through):
            self._calendar_stale_warned = True
            logger.warning("Calendar %s of %s: known holidays until %s, data of %s. Outside the tables gaps "
                                                      "count only within the same trading day: update utils/market_calendar.py.",
                           calendar.get("name"), self.symbol, through, year)

    def _suspicious_last_bar(self, report: dict, closed) -> str | None:
        """
        ISO of the last closed candle if it is anomalous (`suspicious_bars`, intraday only), otherwise None.
        A candle's mask depends only on the preceding `SUSPICIOUS_WINDOW`: the last 21 closed ones are enough.
        WARNING only once per candle (`_suspicious_logged_bar`).
        """
        if report.get("suspicious_bars") is None or closed is None or not len(closed):
            return None
        if not suspicious_bars(closed.iloc[-(SUSPICIOUS_WINDOW + 1):])[-1]:
            return None
        bar = pd.Timestamp(closed.index[-1]).isoformat()
        if bar != self._suspicious_logged_bar:
            logger.warning("Anomalous candle on %s (%s): close far from the median of the previous %d; no new "
                                                      "BUY in this cycle.", self.symbol, bar, SUSPICIOUS_WINDOW)
            self._suspicious_logged_bar = bar
        return bar

    @staticmethod
    def exits_wait(quality: dict | None) -> bool:
        """With DATA_QUALITY_BLOCK and the last closed candle anomalous the strategy's exits wait."""
        return bool(quality and quality.get("block") and "suspicious_bar" in (quality.get("block_reasons") or ()))

    @property
    def quality_alert_after(self) -> pd.Timedelta:
        """After how long the candle quality block becomes an ERROR: max(2 hours, 2 candles)."""
        return max(QUALITY_ALERT_AFTER, 2 * candle_duration(self.cfg.data_interval))

    def _track_quality_block(self, quality: dict | None, hard_block: str | None = None) -> None:
        """
        State of the candle quality block after a cycle: `blocked_since` (reset on unblocking),
        WARNING when the reasons change and INFO at most once an hour when they repeat; ERROR if the new
        BUYs stay suspended for more than `quality_alert_after` (max(2 hours, 2 candles)), then with the same cadence, with
        the text also in `quality_alert`. With another suspension in progress (`hard_block`: old data or market
        closed, insufficient data, archive) no alert and the wait restarts from this cycle.
        """
        self.quality_alert = None
        now = self._now()
        reasons = tuple((quality or {}).get("block_reasons") or ())
        if not reasons:
            if self._quality_blocked_since is not None:
                if (quality or {}).get("error"):
                    logger.warning("Candle quality check of %s failed: the block on new BUYs "
                                                                      "does not apply in this cycle (%s).", self.symbol, quality.get("error"))
                else:
                    logger.info("New BUYs allowed again on %s: candle quality is fine.", self.symbol)
            self._quality_blocked_since = self._quality_alerted_at = self._quality_info_at = None
            self._quality_reasons = ()
            return
        text = self.quality_block(quality) or ", ".join(reasons)
        if reasons != self._quality_reasons:
            logger.warning("New BUYs suspended on %s because of candle quality: %s", self.symbol, text)
            self._quality_info_at = now
        elif self._quality_info_at is None or now - self._quality_info_at >= pd.Timedelta(hours=1):
            logger.info("New BUYs suspended on %s because of candle quality: %s", self.symbol, text)
            self._quality_info_at = now
        self._quality_reasons = reasons
        self._quality_blocked_since = quality.get("blocked_since") or _utc_iso(now)
        if hard_block:
            # Another suspension takes precedence (and its log): the alert does not advance, the wait restarts from here.
            self._quality_alerted_at = _utc_iso(now)
            return
        after = self.quality_alert_after
        since = _naive_or_none(self._quality_blocked_since)
        alerted = _naive_or_none(self._quality_alerted_at)
        if since is not None and now - since > after and (alerted is None or now - alerted >= after):
            self.quality_alert = QUALITY_ALERT_TEXT.format(after=_duration_text(after), reason=text)
            self._quality_alerted_at = _utc_iso(now)
            logger.error("Candle quality of %s: %s", self.symbol, self.quality_alert)

    def restore_quality_block(self, blocked_since, alerted_at=None, reasons=None) -> str | None:
        """
        Resumes `blocked_since`, the last alert and the last reasons (for the log level) saved by the bot
        without a VM in status.json. Unreadable values are ignored: it restarts from zero and the reason comes back (None if
        all is well).
        """
        if isinstance(reasons, list) and all(r in QUALITY_BLOCK_REASONS for r in reasons):
            self._quality_reasons = tuple(reasons)
        problems = []
        for name, value in (("quality_blocked_since", blocked_since), ("quality_alerted_at", alerted_at)):
            if value is not None and _naive_or_none(value) is None:
                problems.append(f"{name} not valid ({value!r})")
        if problems:
            self._quality_blocked_since = self._quality_alerted_at = None
            return "; ".join(problems)
        self._quality_blocked_since = _utc_iso(_naive_or_none(blocked_since)) if blocked_since else None
        self._quality_alerted_at = _utc_iso(_naive_or_none(alerted_at)) if alerted_at else None
        return None

    # ------------------------------------------- Strategy exits
    def _load_exits(self) -> None:
        """
        First time: state of the exits from `last_signal` (status.json or archive); unreadable = WARNING.

        Atomic and only once (lock and double check): a status request that saw «not loaded» before
        the first cycle loaded and perhaps exited does not reload the saved last_signal, which would bring the state
        back to before the exit. A read of /api/status never moves the state back.
        """
        with self._exits_load_lock:
            if self._exits_loaded:
                return
            try:
                self._load_exits_once()
            finally:
                self._exits_loaded = True

    def _load_exits_once(self) -> None:
        saved = self.last_signal.get("strategy_exit") if isinstance(self.last_signal, dict) else None
        if not isinstance(saved, dict) or saved.get("state") is None:
            return                              # no saved state: with an open position it is rebuilt
        try:
            self.exits.load_state(saved["state"])
        except ValueError as exc:
            note = f"state of the strategy exits unreadable ({exc}): it is rebuilt"
            self.exits.note = note
            logger.warning("Strategy exits on %s: %s.", self.symbol, note)

    def _strategy_exits(self, closed, info, position):
        """
        Step of the strategy exits (`StrategyExits`, rule `EXIT_BOT_RULE`):
        (position after, exit order or None, `last_exit` if executed in this cycle, relay reason).
        With fallback or old data, or the archive suspended, no check and the state does not advance: the candles are
        checked at the next good cycle. A relay that blocks leaves the state as it is.
        """
        exits = self.exits
        if not self._exits_loaded:
            self._load_exits()
        if getattr(info, "mock_fallback", False) or self._store_block or self._block_reason(info):
            return position, None, None, None
        if not position or position <= 0:
            exits.flat()
            return position, None, None, None
        if not len(closed):
            # No closed candle: nothing to check and nothing to rebuild from (the state does not advance).
            return position, None, None, None
        entry = _entry_order(self.broker, self.symbol, position)
        entry_price = _real(getattr(entry, "price", None)) if entry is not None else None
        if entry is None or entry_price is None or entry_price <= 0:
            note = ("open position without an executed BUY in the broker's record: strategy exits "
                                        "not checked")
            if exits.note != note:
                logger.warning("Strategy exits on %s: %s.", self.symbol, note)
            exits.note = note
            return position, None, None, None
        trade = exits.trade
        if trade is None or trade.get("entry_order_id") != str(entry.id):
            exits.rebuild(entry_price=entry_price, order_id=str(entry.id), bars=closed,
                          entry_time=getattr(entry, "timestamp", None))
            logger.warning("Strategy exits on %s: %s.", self.symbol, exits.note)
        # With DATA_QUALITY_BLOCK the suspect candles already seen do not count as an exit candle
        # (a candle's mask uses only the preceding ones: no look-ahead); without the block, as before.
        intraday = candle_duration(self.cfg.data_interval) < pd.Timedelta(days=1)   # 1d and longer: not checked
        skip = suspicious_bars(closed) if self.cfg.data_quality_block and intraday else None
        scan = exits.scan(closed, skip=skip)
        if scan.hit is None:
            exits.commit(scan)
            return position, None, None, None
        hit = scan.hit
        gate = self._gate_reason()
        if gate is not None:
            logger.info("Strategy exit on %s pending (%s on candle %s, level %.4f): %s",
                        self.symbol, hit.reason, hit.bar, hit.price, gate)
            return position, None, None, gate
        if self.approvals is not None:
            # The strategy's stop and target are not «protections»: they ask for approval. The state of the
            # exits does not advance (as with the gate): the candle is rechecked until a decision is made.
            self._exit_wants_sell = True
            held = self._prepare_approval(
                OrderIntent(self.symbol, "SELL", position, hit.price, hit.reason), bar=hit.bar, reason=hit.reason,
                client_id=make_client_id(hit.bar, self.symbol, "SELL", self.strategy.name))
            return position, None, None, held
        order, skipped = self.executor.send(
            OrderIntent(self.symbol, "SELL", position, hit.price, hit.reason), since=_now(),
            client_id=make_client_id(hit.bar, self.symbol, "SELL", self.strategy.name))
        if order is None:
            # Already sent or symbol blocked by an uncertain outcome: the state does not advance, as with the gate.
            logger.info("Strategy exit on %s pending (%s on candle %s): %s",
                        self.symbol, hit.reason, hit.bar, skipped)
            return position, None, None, skipped
        if order.status != STATUS_FILLED:
            logger.error("Strategy exit on %s rejected by the broker (%s on candle %s): %s",
                         self.symbol, hit.reason, hit.bar, order.reason)
            return self.broker.get_position(self.symbol), order, None, None
        exits.commit_exit(scan, order)
        logger.warning("Strategy exit on %s: %s on candle %s, level %.4f, executed at %.4f",
                       self.symbol, hit.reason, hit.bar, hit.price, order.price)
        return self.broker.get_position(self.symbol), order, dict(exits.last_exit), None

    def _gate_reason(self) -> str | None:
        """
        Reason for not sending the order given by the gate (`order_gate`), or None. It does not suspend the orders
        (`orders_blocked`): the order is just skipped. A gate that raises counts as «go ahead», like
        a VM probe that fails (VM down): the error goes to the logs.
        """
        gate = self.order_gate
        if gate is None:
            return None
        try:
            reason = gate()
        except Exception as exc:
            logger.error("Order gate failed (%s): order sent", type(exc).__name__)
            return None
        return str(reason) if reason else None

    def _record_equity(self, signal: dict, info) -> None:
        """
        The cycle's equity row, only on real data (with the fallback mock series the price is fake) and only
        with the paper broker: with a real broker every account read would be one more network request.
        """
        broker = self.broker
        if getattr(info, "mock_fallback", False) or not isinstance(broker, PaperBroker):
            return
        # Same computations as PaperBroker.get_account (cash + positions × last price, rounded to 2
        # decimals) without recomputing the order ledger at every cycle.
        market_value = sum(q * broker.last_prices.get(s, 0.0) for s, q in broker.positions.items())
        account = {"cash": round(broker.cash, 2), "equity": round(broker.cash + market_value, 2),
                   "positions": dict(broker.positions)}
        row = equity_row(signal, account, self.symbol)
        self.equity_history.append(row)
        self.results.record(row)

    def equity(self, limit: int = 500) -> dict:
        """
        Equity history for /api/bot/equity: last `limit` rows, from the oldest.
        {"symbol", "initial_capital", "source": "memory" | "state_db" | "state_db+memory", "rows": [{EQUITY_ROW_FIELDS}]}
        "state_db+memory": archive with failed writes, completed with this process's in-memory cycles.
        """
        limit = max(int(limit), 1)
        source, rows = "memory", None
        store = self.state_store
        if store is not None and not store.suspended:
            # Archive on: the history survives restarts. If it cannot be read, the in-memory one.
            try:
                rows, source = store.equity_rows(limit), "state_db"
            except Exception as exc:
                logger.warning("Archive %s: equity history not readable (%s), using the in-memory one",
                               store.name, type(exc).__name__)
                rows = None
        if rows is None:
            source, rows = "memory", list(self.equity_history)[-limit:]
        else:
            # Failed writes: the archive does not have those cycles. They are added from the process's memory, so
            # the last row is always the current account (source "state_db+memory").
            # Only the in-memory rows inside the window read from the archive (or newer): the older ones
            # are not missing, they are just outside `limit`. "state_db+memory" only if after the cut at least
            # one row taken from memory remains.
            stored = {r.get("timestamp") for r in rows}
            start = str(rows[0].get("timestamp") or "") if rows else ""
            extra = [dict(r, _memory=True) for r in self.equity_history
                     if r.get("timestamp") not in stored and str(r.get("timestamp") or "") >= start]
            if extra:
                rows = sorted(rows + extra, key=lambda r: str(r.get("timestamp") or ""))[-limit:]
                if any(r.get("_memory") for r in rows):
                    source = "state_db+memory"
        return {"symbol": self.symbol,
                "initial_capital": _real(getattr(self.broker, "initial_cash", None)) or self.cfg.initial_capital,
                "source": source, "rows": [{k: r.get(k) for k in EQUITY_ROW_FIELDS} for r in rows]}

    def equity_months(self) -> dict:
        """
        Months of the bot's paper account for /api/bot/equity/monthly:
        {"symbol", "initial_capital", "source": "state_db" | "memory", "rule", "first", "last", "cycles", "months",
        "summary", "notes"}. With the archive on, all the recorded cycles (SQL aggregate, not all the rows);
        if it cannot be read, WARNING and memory. Unlike `equity()` the cycles not written are not recovered from
        memory: a note says so. Never called by the bot's cycle.
        60 s cache keyed by (source, writes, failed writes) or (memory, cycles, rows); only one read
        at a time: whoever arrives while another is in progress waits and receives the copy just put in the cache.
        """
        hit = self._months_cached()
        if hit is not None:
            return hit
        with self._months_lock:
            hit = self._months_cached()          # the read just finished by another request
            if hit is not None:
                return hit
            return self._months_read()

    def _months_key(self) -> tuple[tuple, object]:
        """(months cache key, archive to read or None)."""
        store = self.state_store
        if store is not None and not store.suspended:
            return ("state_db", store.writes, store.failed_writes), store
        return ("memory", self.cycles, len(self.equity_history)), None

    def _months_cached(self) -> dict | None:
        key, _ = self._months_key()
        cached = self._months_cache
        if cached is not None and cached[0] == key and _monotonic() - cached[1] < BOT_MONTHS_CACHE_SECONDS:
            return copy.deepcopy(cached[2])
        return None

    def _months_read(self) -> dict:
        """Reads the months (archive or memory) and puts them in the cache; to be called with `_months_lock` held."""
        key, store = self._months_key()
        now = _monotonic()
        source, digests, notes = "memory", None, []
        if store is not None:
            before = getattr(store, "last_months_read", None)
            try:
                digests, skipped = store.equity_month_digests()
                source = "state_db"
            except Exception as exc:
                # The fallback stays in the cache with the archive's key: at most 60 s or until the next
                # write (successful or failed), not a query and a WARNING at every request.
                logger.warning("Archive %s: bot months not readable (%s), using memory",
                               store.name, type(exc).__name__)
                digests = None
            else:
                timing = getattr(store, "last_months_read", None)
                if timing is not None and timing is not before and timing[1] > BOT_MONTHS_SLOW_SECONDS:
                    logger.warning("Archive %s: bot months read in %.1f s with the archive lock held "
                                                                      "(the writing cycle waits), after %.1f s waiting for the lock",
                                   store.name, timing[1], timing[0])
        if digests is None:
            digests, skipped = month_digests(list(self.equity_history))
            notes.append(BOT_MONTHS_MEMORY)
        elif store.failed_writes > 0:
            notes.append(BOT_MONTHS_FAILED_WRITES)
        out = {"symbol": self.symbol,
               "initial_capital": _real(getattr(self.broker, "initial_cash", None)) or self.cfg.initial_capital,
               "source": source, "rule": BOT_MONTHS_RULE, **monthly_from_digests(digests, skipped), "notes": notes}
        self._months_cache = (key, now, out)
        return copy.deepcopy(out)

    def _risk_context(self, info, price: float, position, closed) -> RiskContext:
        """
        Context of the risk check: closed candle on which the decision is made, equity with the broker's
        exact values (cash + position × close of the last closed candle) and entry price
        of the open position.
        No extra request to the broker: only attributes are read (None if missing).
        """
        cash = _real(getattr(self.broker, "cash", None))
        pos = _real(position)
        # Peak and drawdown on the close of the last closed candle, like close[t] in the event-driven backtest;
        # the cycle's price (`price`, candle being formed) stays for the stop. Without closed
        # candles the cycle's price is used.
        mark = _real(float(closed["close"].iloc[-1])) if len(closed) else None
        mark = mark if mark is not None and mark > 0 else price
        equity = cash + pos * mark if cash is not None and pos is not None else None
        account = AccountView(cash=cash, position=pos,
                              fee_bps=getattr(self.broker, "fee_bps", self.strategy.params.fee_bps),
                              slippage_bps=getattr(self.broker, "slippage_bps", self.cfg.slippage_bps))
        bar = pd.Timestamp(closed.index[-1]).isoformat() if len(closed) else None
        return RiskContext(data_info=info, price=price, account=account, bar=bar, equity=equity,
                           entry_price=_entry_price(self.broker, self.symbol, pos))

    # ------------------------------------------- Closed candles
    def data_readiness(self, data, info) -> tuple:
        """
        (closed candles, reason «insufficient data» or None) for the downloaded data: the same rule
        for the cycle and for `/api/data-health`. Normalizes the index (UTC without a zone; `ValueError` if
        it is not an ascending index of dates without duplicates) and `info`, then counts the closed candles
        against `bars_needed`. It does not call the strategy: if `generate_signals` rejects data that is
        enough for its warm-up, the cycle finds out by evaluating (`_short_after_rejection`).
        """
        data = _check_index(data)
        info = _naive_info(info)
        if not len(data):
            return data, f"insufficient data: 0 closed candles, {self.bars_needed} needed: no order"
        return self._closed_bars(data, info)

    def _now(self) -> pd.Timestamp:
        """The engine's time (`clock`) in UTC without a zone."""
        return _naive_utc(self.clock())

    def _block_reason(self, info) -> str | None:
        return _block_reason(info, self._now())

    @property
    def bars_needed(self) -> int:
        """
        Minimum closed candles to evaluate the signal, the same with which the backtest evaluates the
        first bar: the strategy's `warmup_bars() + 1` and, if `generate_signals` wants more,
        those: the event-driven backtest's `signal_min_bars`, measured the first time the strategy
        rejects the closed candles, or the minimum it declares with `InsufficientDataError` (with
        abundant data it is not needed and costs nothing). For the moving-average crossover it is
        `long_window` (it used to be `long_window + 1`: with a signal already at 1 on the first bar the bot
        bought one bar after the backtest).
        """
        base = max(int(self.strategy.warmup_bars()) + 1, 1)
        if self._min_bars is not None and self._min_bars[0] == self._strategy_id():
            return max(base, self._min_bars[1])
        return base

    def _strategy_id(self) -> str:
        params = self.strategy.params
        params = dataclasses.asdict(params) if dataclasses.is_dataclass(params) else dict(vars(params))
        return json.dumps([_code_fingerprint(type(self.strategy)), params], sort_keys=True, default=str)

    def _short_after_rejection(self, data, closed) -> str | None:
        """
        `generate_signals` rejected the closed candles (ValueError): measures once the minimum bars
        it accepts (the event-driven backtest's `signal_min_bars`; only the number counts, so
        it is measured on all the downloaded data) and returns the reason «insufficient data» if the
        closed ones are fewer than that, otherwise None (the error is another one and stays a cycle error).
        """
        base = self.bars_needed
        try:
            self.strategy.generate_signals(data.copy())
        except InsufficientDataError as exc:
            # Too few bars even with all the downloaded data (the strategy says so): «insufficient
            # data» with the strategy's minimum, not a cycle error.
            found = _INSUFFICIENT.search(str(exc))
            need = max(base, int(found.group(1))) if found else max(base, len(data) + 1)
            # It is remembered as the measured minimum: bars_needed and data_readiness (/api/data-health) use it.
            self._min_bars = (self._strategy_id(), need)
            return f"insufficient data: {len(closed)} closed candles, {need} needed: no order"
        except ValueError:
            # It rejects even all the downloaded data for another reason (columns, values): it stays
            # the strategy's error.
            return None
        from backtest.event_driven import signal_min_bars   # local: the backtest imports core.pipeline
        need = max(base, int(signal_min_bars(self.strategy, data, guess=base)))
        self._min_bars = (self._strategy_id(), need)
        if len(closed) < need:
            return f"insufficient data: {len(closed)} closed candles, {need} needed: no order"
        return None

    def _closed_bars(self, data, info) -> tuple:
        """
        (closed candles of `data`, reason not to evaluate or None). The last candle is closed
        only if start + duration + a margin (one minute, at most a fifth of the duration) has
        passed both for `clock()` and for the download time (`info.fetched_at`): data taken
        from the cache or from a delayed feed does not close a candle that, when it was
        downloaded, was still forming. Without the download time (`fetched_at` missing or
        ≤ 0) the last candle stays open (prudent rule: at most one candle of delay);
        the one before it is closed because a newer one already exists. It holds for every interval: with daily SPY
        today's candle is used from the following UTC midnight. The candle being formed is never
        used: if the closed ones are fewer than `bars_needed` (the strategy's `warmup_bars() + 1`), no
        signal and no orders.
        """
        duration = candle_duration(self.cfg.data_interval)
        fetched = _fetched_time(info)
        end = pd.Timestamp(data.index[-1]) + duration + _close_margin(self.cfg.data_interval)
        closed = data if fetched is not None and end <= min(self._now(), fetched) else data.iloc[:-1]
        need = self.bars_needed
        if len(closed) < need:
            return closed, f"insufficient data: {len(closed)} closed candles, {need} needed: no order"
        return closed, None

    def _signal_key(self, closed, info) -> dict:
        """
        What identifies an evaluation: last closed candle (start and close), source,
        symbol, interval, strategy and parameters. It goes through JSON, so the one saved in
        status.json (bot without a VM) is compared with the new one.
        """
        params = self.strategy.params
        # Fingerprint window: long_window for the moving-average crossover (the long-standing key), otherwise the
        # bars the strategy uses.
        window = getattr(params, "long_window", None) or self.bars_needed - 1
        params = dataclasses.asdict(params) if dataclasses.is_dataclass(params) else dict(vars(params))
        # Fingerprint of the last long_window + 1 closes: it catches the source's corrections even
        # on the candles before the last one, which the strategy uses.
        tail = closed["close"].iloc[-(window + 1):].to_numpy(dtype="<f8")
        closes = hashlib.sha256(np.ascontiguousarray(tail).tobytes()).hexdigest()[:16]
        key = {"version": SIGNAL_KEY_VERSION, "symbol": self.symbol, "interval": self.cfg.data_interval,
               "source": info.source, "bar": pd.Timestamp(closed.index[-1]).isoformat(),
               "bar_close": float(closed["close"].iloc[-1]), "closes": closes, "strategy": self.strategy.name,
               "code": _code_fingerprint(type(self.strategy)), "params": params}
        return json.loads(json.dumps(key, default=str))

    def _evaluate(self, closed, key: dict) -> tuple[dict, bool]:
        """
        (strategy's signal, reused?). With the same key as the last evaluation and the
        same evaluation function the signal is reused without recomputing; the first time
        the key may come from `last_signal` (reloaded from status.json by the bot without a VM).
        """
        method = self.strategy.latest_signal
        evaluator = getattr(method, "__func__", method)
        cache = self._signal_cache
        if cache is None and isinstance(self.last_signal, dict) and self.last_signal.get("signal_key") == key:
            raw = _strategy_output_from(self.last_signal)
            cache = {"key": key, "raw": raw, "evaluator": None} if raw is not None else None
        if cache is not None and cache["key"] == key and cache["evaluator"] in (None, evaluator):
            logger.debug("Signal of %s reused: candle %s already evaluated.", self.symbol, key["bar"])
            return dict(cache["raw"]), True
        raw = self.strategy.latest_signal(closed)
        self._signal_cache = {"key": key, "raw": dict(raw), "evaluator": evaluator}
        return raw, False

    def _data_status(self) -> dict | None:
        """
        Provenance and age of the data of the bot's last cycle, for /api/status.

        `fetcher.last_info` is not used: the same fetcher also serves the dashboard's
        backtests (another symbol and interval), which would overwrite it.
        """
        info = self.last_data_info
        if info is None:
            return None
        out = info.to_dict()
        age = bar_age(info.last_bar, self._now())
        out["age_seconds"] = round(age.total_seconds()) if age is not None else None
        # Same check as the cycle (normally DataGuard, which recomputes the data's age now),
        # without target or price. A RiskManager that cannot do it must not make /api/status fail.
        try:
            out["orders_blocked"] = self.risk.review(None, RiskContext(data_info=info)).blocked
        except Exception as exc:
            out["orders_blocked"] = f"check not available: {type(exc).__name__}: {exc}"
        out["quality"] = self._quality
        quality_block = self.quality_block(self._quality)
        if self._short_data or self._store_block or quality_block:  # insufficient or invalid candles, archive
            out["orders_blocked"] = "; ".join(
                r for r in (self._short_data, self._store_block, quality_block, out["orders_blocked"]) if r)
        return out

    # ------------------------------------ Technical consensus
    @property
    def rating_fetcher(self) -> MarketDataFetcher:
        """
        Technical consensus fetcher (/api/rating and the bot's filter), separate from the bot's: its
        downloads change neither `last_source_used` nor the bot series' cache. Created on first use.
        """
        with self._rating_fetcher_lock:
            if self._rating_fetcher is None:
                self._rating_fetcher = MarketDataFetcher(source=self.cfg.data_source, cache_ttl_seconds=300,
                                                      fallback=getattr(self.cfg, "data_fallback", None) or None)
            return self._rating_fetcher

    def _rating_review(self, target: Target, context: RiskContext) -> str | None:
        """
        Consensus filter for a BUY that would go out: None if it is off or lets it pass, otherwise the
        note of the denied BUY. Logged with its own prefix: WARNING when the note changes, INFO when it repeats.
        """
        if self.rating_filter is None:
            return None
        decision = self.rating_filter.review(target, context)
        note = decision.note if decision.target is None else None
        if note:
            level = logger.warning if note != self._last_rating_note else logger.info
            level("Consensus filter on %s: %s", self.symbol, note)
        self._last_rating_note = note
        return note

    def _daily_rating(self) -> dict:
        """
        The bot symbol's 1d consensus for `RatingFilter`: daily candles (2 years) from the
        consensus fetcher, only those closed both now and at the download time (without the download time the last
        one stays open, as in the cycle). Fallback data (mock instead of Yahoo) → `ValueError`: the filter
        treats it as «not available». The result is reused for `RATING_FILTER_TTL` seconds; errors
        are not (the fetcher already has its own 5-minute cache).
        """
        now = self._now()
        cached = self._rating_cache
        if cached is not None and pd.Timedelta(0) <= now - cached[0] < pd.Timedelta(seconds=RATING_FILTER_TTL):
            return dict(cached[1])
        data, info = self.rating_fetcher.get_ohlcv_with_info(self.symbol, TIMEFRAME_PERIODS["1d"], "1d")
        data = _check_index(data)
        info = _naive_info(info)
        if info.mock_fallback:
            raise ValueError(f"fallback data: {info.source} instead of {info.requested_source}")
        fetched = _fetched_time(info)
        closed = last_closed(data, "1d", min(now, fetched)) if fetched is not None else data.iloc[:-1]
        rated = technical_rating(closed)
        out = {k: rated.get(k) for k in ("label", "label_text", "score", "bar")}
        if rated.get("reason"):
            out["reason"] = rated["reason"]
        out.update(data_source=info.source, checked_at=now.isoformat())
        self._rating_cache = (now, out)
        return dict(out)

    def _cash(self) -> float | None:
        return self.executor.cash()

    def _size_buy(self, price: float, target: Target, position: float | None = None, market=None):
        """
        Sizes the purchase for `target` with the engine's `Sizer`; notes the reason if it is skipped. `market`
        (`MarketView`) reaches the sizer only if it has `market_view`: the three-argument ones
        keep working.
        """
        # Only what is needed is read: with a real broker every read is a network request.
        account = account_view(self.broker, self.symbol, position=position, read_position=False,
                               read_cash=getattr(self.sizer, "needs_cash", True),
                               fee_bps=self.strategy.params.fee_bps, slippage_bps=self.cfg.slippage_bps)
        if hasattr(self.sizer, "market_view"):
            sizing = self.sizer.size(target, price, account, market)
        else:
            sizing = self.sizer.size(target, price, account)
        self._buy_skip_reason = None if sizing.intent is not None else sizing.skipped
        return sizing

    def _daily_budget(self, sizing, price: float, market):
        """
        Day's loss budget on the sized BUY: (sizing, note). Only with RISK_DAILY_LOSS_PCT
        on; the quantity is reduced, or the BUY is skipped with the reason «risk_daily_budget» (`ProtectionRisk.daily_budget`).
        The stop is the nearest among STOP_LOSS_PCT, RISK_STOP_LOSS_PCT and the «volatility» sizing's ATR stop.
        """
        protection = self.protection
        if protection is None or protection.daily_loss_pct <= 0 or sizing.intent is None:
            return sizing, None
        fill = price * (1 + self.cfg.slippage_bps / 10_000)
        atr_mult = getattr(self.sizer, "atr_mult", None) if hasattr(self.sizer, "market_view") else None
        distance = stop_distance(
            fill, strategy_stop_pct=self.exits.stop_loss_pct if self.exits is not None else None,
            risk_stop_pct=protection.stop_loss_pct, atr=market.atr if market is not None else None,
            atr_mult=atr_mult)
        intent, note, _ = protection.daily_budget(sizing.intent, fill, distance)
        if intent is None:
            return Sizing(None, note), note
        return (sizing if intent is sizing.intent else Sizing(intent, sizing.skipped)), note

    def _buy_quantity(self, price: float) -> float:
        """
        Quantity to buy to enter fully (weight 1) at price `price`:
        fixed (TRADE_QUANTITY > 0) or a percentage of the available
        liquidity (POSITION_SIZE_PCT), net of costs and rounded down
        to 6 decimals. 0.0 if the purchase is skipped: the reason is in
        `_buy_skip_reason`. Delegates to the `Sizer` (core/pipeline.py). Without candles there is no
        volatility: with SIZER=volatility it gives 0.0 with the missing-ATR reason (the cycle
        instead passes the signal candle's ATR).
        """
        sizing = self._size_buy(price, Target(self.symbol, 1.0))
        return sizing.intent.quantity if sizing.intent is not None else 0.0

    def strategy_summary(self) -> tuple[str, dict]:
        """
        (name, specific parameters) of the bot's strategy, for the INFO line at startup: the
        `param_specs` fields (windows for the moving averages, STRATEGY_PARAMS completed with the defaults for the others);
        for an unregistered strategy (tests) the parameters are empty.
        """
        params = self.strategy.params
        specs = getattr(type(self.strategy), "param_specs", ()) or ()
        return self.strategy.name, {s.name: getattr(params, s.name, None) for s in specs}

    # ------------------------------------------------------------ Loop
    async def _loop(self) -> None:
        assert self._stop_event is not None
        logger.info("Bot started on %s (interval %ss).", self.symbol, self.cfg.loop_interval_seconds)
        logger.info("%s", strategy_log_line(self))
        while not self._stop_event.is_set():
            try:
                await asyncio.to_thread(self.run_cycle)
            except Exception:
                pass  # already logged in run_cycle; the loop continues
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=self.cfg.loop_interval_seconds)
            except asyncio.TimeoutError:
                continue
        logger.info("Bot stopped.")

    async def start(self) -> bool:
        if self.is_running:
            return False
        self._stop_event = asyncio.Event()
        self.started_at = _now()
        # ENTRY_AFTER_NEW_CROSS: at every start (also the relay's take) a new crossover is awaited.
        self._await_cross = bool(getattr(self.cfg, "entry_after_new_cross", False))
        self._task = asyncio.create_task(self._loop(), name="trading-loop")
        return True

    async def stop(self) -> bool:
        if not self.is_running:
            return False
        assert self._stop_event is not None and self._task is not None
        task = self._task
        self._stop_event.set()
        await task
        # if a new task has started in the meantime (start during stop) that one stays: it must not be lost
        if self._task is task:
            self._task = None
        return True
