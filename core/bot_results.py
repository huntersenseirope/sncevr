# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""
core/bot_results.py
===================
The bot's results for the API: trades, profit, daily returns and the strategy's
fitness. Server only (not in PY_FILES). Read-only: it never takes the cycle lock, sends no order and changes
nothing in the bot.

Data come from the archive (STATE_DB_PATH) if it is on and readable, otherwise from the process's memory
(reset on restart); `source` says which. The fitness is computed by `refresh_fitness` (a background task of
main.py while the bot runs) and `fitness_status` only returns the last result.

The backtest that completes the paper days is that of the bot's configuration over at most 60 days. The
day in progress counts only from the backtest and only if it is the one missing to reach 60 days. The
protections (`RISK_*`) and the consensus filter (`RATING_FILTER`) are not simulated.
"""

from __future__ import annotations

import copy
import dataclasses
import threading
import time
from datetime import timedelta

from execution.broker import PaperBroker
from execution.trades import trades_from_orders
from strategy import fitness
from utils.data_fetcher import MarketDataFetcher, backtest_bars_per_year, max_period
from utils.logger import get_logger
from web.bot_results import daily_response, profit_response, trades_response

logger = get_logger(__name__)

FITNESS_RETRY_SECONDS = 3600
NOT_COMPUTED = "not computed yet: it is computed while the bot is running"
MEMORY_NOTE = "From the server memory: reset on restart"
FAILED_WRITES_NOTE = "Archive with failed writes: the records not written are missing"
ARCHIVE_ERROR_NOTE = "Archive not readable: the server memory is used"
ARCHIVE_BUSY_NOTE = "archive being read: showing this process's memory"
VIEW_LOCK_WAIT = 0.2                     # seconds a public GET waits for another read of the archive
NOT_PAPER_NOTE = "Orders are kept only for the paper broker"
_monotonic = time.monotonic


def _temporary_fetcher(cfg) -> MarketDataFetcher:
    """A fetcher of its own: the bot's cache and `last_source_used` stay untouched."""
    return MarketDataFetcher(source=cfg.data_source, fallback=getattr(cfg, "data_fallback", None) or None)


class BotResults:
    def __init__(self, engine) -> None:
        self.engine = engine
        self.fetcher_factory = _temporary_fetcher
        self._memory: fitness.DayBook | None = None
        self._memory_lock = threading.Lock()
        self._archive: tuple | None = None            # (store, DayBook, last id read)
        self._archive_lock = threading.Lock()
        self._archive_warned = False
        self._refresh_lock = threading.Lock()
        self._status = self._shape(fitness.strategy_fitness([], []), None, None, NOT_COMPUTED, None)
        self._key: tuple | None = None
        self._backtest: tuple | None = None           # (first paper day or today, returns, info)
        self._failed: tuple | None = None             # (retry at, info)

    # ------------------------------------------------------------ Sources
    def _initial_capital(self) -> float:
        value = getattr(self.engine.broker, "initial_cash", None)
        return value if isinstance(value, (int, float)) and value > 0 else self.engine.cfg.initial_capital

    def record(self, row: dict) -> None:
        """One equity row of the cycle into the memory's daily summary. Never raises."""
        try:
            with self._memory_lock:
                if self._memory is None:
                    self._memory = fitness.DayBook(self._initial_capital())
                self._memory.add(row)
        except Exception:                             # noqa: BLE001 - information only: the cycle goes on
            logger.exception("Daily summary not updated")

    def _store(self):
        store = self.engine.state_store
        return store if store is not None and not store.suspended else None

    def _archive_failed(self, exc: Exception) -> None:
        if not self._archive_warned:
            self._archive_warned = True
            logger.warning("Bot results: archive not readable (%s), using memory", type(exc).__name__)

    def _memory_notes(self) -> list[str]:
        notes = [MEMORY_NOTE]
        store = self.engine.state_store
        if store is not None:
            notes.append(store.suspended or ARCHIVE_ERROR_NOTE)
        return notes

    def days(self, block: bool = False) -> tuple[str, fitness.DayBook, list[str]]:
        """
        (source, a copy of the daily summaries, notes). The archive is read incrementally. The first read is
        long: without `block` (the public GETs, which share the thread pool with the bot's cycle) a read
        already running is not waited for and the memory is returned with a note.
        """
        store = self._store()
        busy = False
        if store is not None:
            try:
                if self._archive_lock.acquire(timeout=-1 if block else VIEW_LOCK_WAIT):
                    try:
                        out = self._read_archive(store)
                    finally:
                        self._archive_lock.release()
                    self._archive_warned = False
                    return "state_db", out, [FAILED_WRITES_NOTE] if store.failed_writes else []
                busy = True
            except Exception as exc:                  # noqa: BLE001
                self._archive_failed(exc)
        with self._memory_lock:
            book = self._memory.copy() if self._memory is not None else fitness.DayBook(self._initial_capital())
        return "memory", book, [ARCHIVE_BUSY_NOTE] if busy else self._memory_notes()

    def _read_archive(self, store) -> fitness.DayBook:
        """A copy of the archive's daily summaries; the caller holds `_archive_lock`."""
        if self._archive is None or self._archive[0] is not store:
            self._archive = (store, fitness.DayBook(self._initial_capital()), 0)
        _, book, last_id = self._archive
        while batch := store.equity_rows_after(last_id):
            for last_id, row in batch:
                book.add(row)
            self._archive = (store, book, last_id)
        return book.copy()

    def orders(self) -> tuple[str, list[dict], list[str]]:
        """(source, executed orders oldest first, notes)."""
        broker = self.engine.broker
        if not isinstance(broker, PaperBroker):
            return "memory", [], [NOT_PAPER_NOTE]
        store = self._store()
        if store is not None:
            try:
                orders = store.filled_orders()
                return "state_db", orders, [FAILED_WRITES_NOTE] if store.failed_writes else []
            except Exception as exc:                  # noqa: BLE001
                self._archive_failed(exc)
        with broker._lock:
            orders = [o.to_dict() for o in broker.orders]
        return "memory", orders, self._memory_notes()

    def _fee_bps(self) -> float:
        return getattr(self.engine.broker, "fee_bps", self.engine.cfg.fee_bps)

    def _last_prices(self) -> dict:
        return dict(getattr(self.engine.broker, "last_prices", {}))

    def _account(self) -> dict | None:
        """The broker's account, or None as in /api/status when it is not the real one."""
        engine = self.engine
        store = engine.state_store
        if store is not None and engine.store_block and not store.loaded and store.writes == 0:
            return None
        try:
            return engine.broker.get_account()
        except NotImplementedError:
            return None

    # ------------------------------------------------------------ Responses
    def trades_view(self, limit: int, offset: int, reserve: bool) -> dict:
        source, orders, notes = self.orders()
        trades = trades_from_orders(orders, self._fee_bps(), self._last_prices())
        return trades_response(symbol=self.engine.symbol, source=source, reserve=reserve, notes=notes,
                               trades=trades, limit=limit, offset=offset)

    def profit_view(self, reserve: bool) -> dict:
        _, orders, order_notes = self.orders()
        source, book, notes = self.days()
        return profit_response(symbol=self.engine.symbol, source=source, reserve=reserve,
                               notes=notes + order_notes, initial_capital=self._initial_capital(),
                               account=self._account(), orders=orders, fee_bps=self._fee_bps(),
                               last_prices=self._last_prices(), digests=book.digests())

    def daily_view(self, days: int, reserve: bool) -> dict:
        _, orders, order_notes = self.orders()
        source, book, notes = self.days()
        return daily_response(symbol=self.engine.symbol, source=source, reserve=reserve,
                              notes=notes + order_notes, digests=book.digests(),
                              today=self.engine._now().date().isoformat(),
                              trades=trades_from_orders(orders, self._fee_bps()), days=days)

    # ------------------------------------------------------------ Fitness
    @staticmethod
    def _shape(result: dict, source, computed_at, reason, backtest) -> dict:
        return {**result, "source": source, "computed_at": computed_at, "reason": reason, "backtest": backtest}

    def fitness_status(self) -> dict:
        """The last computed fitness. No I/O."""
        return copy.deepcopy(self._status)

    def refresh_fitness(self) -> bool:
        """
        Recomputes the fitness if the day, the first paper day or the source changed, or a failed backtest
        is due again. False if a refresh is already running. Never raises.
        """
        if not self._refresh_lock.acquire(blocking=False):
            return False
        try:
            self._refresh()
        except Exception as exc:                      # noqa: BLE001 - information only
            logger.warning("Strategy fitness not computed (%s)", type(exc).__name__)
        finally:
            self._refresh_lock.release()
        return True

    def _refresh(self) -> None:
        now = self.engine._now()
        today = now.date().isoformat()
        source, book, _ = self.days(block=True)       # never judged from the temporary memory view
        first = book.first_real_day
        key = (today, first, source)
        due = self._failed is not None and _monotonic() >= self._failed[0]
        if key == self._key and not due:
            return
        paper = fitness.paper_returns(fitness.daily_rows(book.digests(), today))
        returns, info = [], None
        if len(paper) >= fitness.LONG_DAYS:
            self._failed = None
        else:
            returns, info = self._backtest_for(first or today)
        cut = first or today
        result = fitness.strategy_fitness(paper, returns, first_paper_day=cut)
        if result["state"] == fitness.INSUFFICIENT and cut == today:
            # Yahoo's "60d" includes today, so at most 59 complete days: the backtest's day in progress may
            # complete the window. The paper account's day takes its place tomorrow.
            tomorrow = (now.date() + timedelta(days=1)).isoformat()
            completed = fitness.strategy_fitness(paper, returns, first_paper_day=tomorrow)
            if completed["state"] != fitness.INSUFFICIENT:
                result = completed
        self._status = self._shape(result, source, now.isoformat() + "+00:00", self._reason(result, info), info)
        self._key = key

    @staticmethod
    def _reason(result: dict, info: dict | None) -> str | None:
        if result["state"] != fitness.INSUFFICIENT:
            return None
        text = f"{result['days']} of {result['long_days']} days"      # paper and backtest days have their own row
        if info and info["error"]:
            text += f"; backtest not available ({info['error']})"
        return text

    def _backtest_for(self, anchor: str) -> tuple[list, dict]:
        """The backtest's daily returns, computed once per `anchor` and retained; a failure waits an hour."""
        if self._backtest is not None and self._backtest[0] == anchor:
            return self._backtest[1], dict(self._backtest[2])
        if self._failed is not None and _monotonic() < self._failed[0]:
            return [], dict(self._failed[1])
        try:
            returns, info = self._bot_backtest()
        except Exception as exc:                      # noqa: BLE001 - network, too few candles...
            cfg = self.engine.cfg
            returns, info = [], {"period": max_period("60d", cfg.data_interval), "interval": cfg.data_interval,
                                 "data_source": None, "days": 0, "error": type(exc).__name__}
        if info["error"]:
            self._failed = (_monotonic() + FITNESS_RETRY_SECONDS, info)
        else:
            self._failed, self._backtest = None, (anchor, returns, info)
        return returns, dict(info)

    def _bot_backtest(self) -> tuple[list, dict]:
        """(daily returns, info) of the bot's configuration over at most 60 days; no days on simulated data."""
        from core.engine import _fixed_quantity, _share_pct, _sizer_name      # the engine imports this module
        from web.report import check_sizing, run_engine

        engine, cfg = self.engine, self.engine.cfg
        interval = cfg.data_interval
        period = max_period("60d", interval)
        data, data_info = self.fetcher_factory(cfg).get_ohlcv_with_info(engine.symbol, period, interval)
        info = {"period": period, "interval": interval, "data_source": data_info.source, "days": 0, "error": None}
        if data_info.source == "mock" or data_info.mock_fallback:
            info["error"] = "simulated data"
            return [], info
        params = dataclasses.replace(
            engine.strategy.params, initial_capital=cfg.initial_capital, fee_bps=cfg.fee_bps,
            slippage_bps=cfg.slippage_bps, position_size_pct=_share_pct(cfg.position_size_pct), rating_filter="off")
        sizer = _sizer_name(cfg)
        used, spec = check_sizing("auto", _fixed_quantity(cfg.trade_quantity) if sizer == "fixed" else 0,
                                  sizer=sizer, risk_pct=cfg.sizer_risk_pct, atr_mult=cfg.sizer_atr_mult,
                                  atr_window=cfg.sizer_atr_window)
        result = run_engine(type(engine.strategy)(params), data,
                            backtest_bars_per_year(engine.symbol, interval, data_info.source), used,
                            spec["trade_quantity"], engine.symbol, volatility=spec["volatility"])
        returns = fitness.backtest_returns(result.equity_curve, cfg.initial_capital)
        info["days"] = len(returns)
        return returns, info
