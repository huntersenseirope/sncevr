# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""BotResults: sources, daily summaries and the bot's backtest for the fitness. No network."""

import json
import threading
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pandas as pd
import pytest

import core.bot_results as bot_results
import core.engine as engine_module
from config import Settings
from core.engine import TradingEngine
from strategy import fitness
from tests.test_state_db import FULL, _cycles, _engine
from utils.data_fetcher import DataInfo, backtest_bars_per_year, generate_mock_ohlcv
from web.bot_results import SHORTER_PERIOD_NOTE, daily_response, profit_response
from web.report import check_sizing, run_engine

NOW = pd.Timestamp("2026-06-15 12:00")


class _Fetcher:
    """Fake source of the fitness backtest: counts the downloads, can fail or answer with simulated data."""

    def __init__(self, source="yahoo", error=None):
        self.calls, self.source, self.error = [], source, error

    def get_ohlcv_with_info(self, symbol, period, interval, use_cache=True):
        self.calls.append((symbol, period, interval))
        if self.error:
            raise self.error
        index = pd.date_range(end=NOW, periods=60 * 24, freq="h")
        data = generate_mock_ohlcv(symbol, period, interval).iloc[-len(index):].copy()
        data.index = index[-len(data):]
        return data, DataInfo(symbol=symbol, interval=interval, requested_source="yahoo", source=self.source,
                              rows=len(data), last_bar=data.index[-1].isoformat(), fetched_at=0.0)


def _bare(fetcher=None, now=NOW, **changes):
    cfg = replace(Settings(), data_source="mock", symbol="BTC-USD", data_interval="1h", data_period="60d",
                  **changes)
    clock = {"t": now}
    eng = TradingEngine(cfg, clock=lambda: clock["t"])
    fetcher = fetcher or _Fetcher()
    eng.results.fetcher_factory = lambda _cfg: fetcher
    return eng, fetcher, clock


def _row(when, equity, source="yahoo"):
    return {"timestamp": when.strftime("%Y-%m-%dT%H:%M:%S+00:00"), "price": 100.0, "cash": 0.0,
            "equity": equity, "position": 1.0, "action": "HOLD", "data_source": source}


def _record(eng, row):
    eng.equity_history.append(row)
    eng.results.record(row)


def test_more_than_2000_one_minute_rows_over_three_days_are_all_counted():
    eng, _, _ = _bare()
    start = datetime(2026, 6, 10, tzinfo=timezone.utc)
    for i in range(3 * 1440):
        _record(eng, _row(start + timedelta(minutes=i), 10_000 + i))
    assert len(eng.equity_history) == 2000
    source, book, notes = eng.results.days()
    digests = book.digests()
    assert source == "memory" and [d["cycles"] for d in digests] == [1440, 1440, 1440]
    assert digests[0]["first"]["equity"] == 10_000 and bot_results.MEMORY_NOTE in notes


def test_memory_and_archive_give_the_same_digests_and_orders(tmp_path, monkeypatch):
    stamps = iter(f"2026-06-{10 + i // 2:02d}T{i % 2:02d}:00:00+00:00" for i in range(100))
    monkeypatch.setattr(engine_module, "_now", lambda: next(stamps))
    eng, fetcher = _engine(tmp_path / "bot.db", monkeypatch)
    _cycles(eng, fetcher, 3)
    first = eng.results.days()
    _cycles(eng, fetcher, 2)                                    # the second read is incremental
    source, book, notes = eng.results.days()
    assert source == "state_db" and notes == [] and first[1].digests() != book.digests()
    order_source, orders, _ = eng.results.orders()
    assert order_source == "state_db" and len(orders) == 3
    monkeypatch.setattr(eng.state_store, "suspended", "archive test: suspended")
    memory_source, memory_book, memory_notes = eng.results.days()
    assert memory_source == "memory" and "archive test: suspended" in memory_notes
    assert memory_book.digests() == book.digests()
    assert eng.results.orders()[1] == orders


def test_archive_read_errors_fall_back_to_memory_with_one_warning(tmp_path, monkeypatch, caplog):
    eng, fetcher = _engine(tmp_path / "bot.db", monkeypatch)
    _cycles(eng, fetcher, 2)

    def broken(*a, **k):
        raise OSError("disk")

    monkeypatch.setattr(eng.state_store, "equity_rows_after", broken)
    monkeypatch.setattr(eng.state_store, "filled_orders", broken)
    with caplog.at_level("WARNING"):
        assert eng.results.days()[0] == "memory" and eng.results.orders()[0] == "memory"
        eng.results.days()
    assert sum("archive not readable" in r.message for r in caplog.records) == 1


def test_before_the_first_computation_the_status_says_so_without_downloading():
    eng, fetcher, _ = _bare()
    for _ in range(3):
        out = eng.results.fitness_status()
    assert out["state"] == "insufficient data" and out["reason"] == bot_results.NOT_COMPUTED
    assert out["computed_at"] is None and out["backtest"] is None and fetcher.calls == []
    out["state"] = "changed"
    assert eng.results.fitness_status()["state"] == "insufficient data"


def test_one_download_across_refreshes_and_the_next_day_adds_a_paper_day():
    eng, fetcher, clock = _bare()
    _record(eng, _row(NOW.to_pydatetime(), 10_000.0))
    for _ in range(5):
        assert eng.results.refresh_fitness() is True
    first = eng.results.fitness_status()
    assert fetcher.calls == [("BTC-USD", "60d", "1h")]
    assert first["backtest"]["error"] is None and first["paper_days"] == 0
    assert first["backtest_days"] == first["days"] and first["to"] < "2026-06-15"
    clock["t"] = NOW + pd.Timedelta(days=1)
    _record(eng, _row(clock["t"].to_pydatetime(), 10_100.0))
    eng.results.refresh_fitness()
    second = eng.results.fitness_status()
    assert len(fetcher.calls) == 1
    assert second["paper_days"] == 1 and second["to"] == "2026-06-15"
    assert second["days"] == min(first["days"] + 1, 60) and second["computed_at"].startswith("2026-06-16")


def _with_backtest_days(eng, monkeypatch, last, count):
    """The fitness backtest returns `count` consecutive days up to `last`."""
    days = [(d.date().isoformat(), 0.1) for d in pd.date_range(end=last, periods=count, freq="D")]
    info = {"period": "60d", "interval": "5m", "data_source": "yahoo", "days": count, "error": None}
    monkeypatch.setattr(eng.results, "_bot_backtest", lambda: (days, dict(info)))


@pytest.mark.parametrize("hour", [0, 12, 23])
@pytest.mark.parametrize("started", [True, False])
def test_yahoo_sixty_days_with_today_are_enough_after_a_restart(monkeypatch, hour, started):
    now = NOW.normalize() + pd.Timedelta(hours=hour)
    eng, _, clock = _bare(now=now)
    _with_backtest_days(eng, monkeypatch, now, 60)              # 59 complete days and today, as Yahoo's "60d"
    if started:
        _record(eng, _row(now.to_pydatetime(), 10_000.0))
    eng.results.refresh_fitness()
    out = eng.results.fitness_status()
    assert (out["days"], out["backtest_days"], out["paper_days"]) == (60, 60, 0)
    assert out["state"] != "insufficient data" and out["reason"] is None and out["to"] == "2026-06-15"
    if started:                                                 # the paper day replaces the backtest's one
        clock["t"] = now + pd.Timedelta(days=1)
        _record(eng, _row(clock["t"].to_pydatetime(), 10_100.0))
        eng.results.refresh_fitness()
        out = eng.results.fitness_status()
        assert (out["days"], out["backtest_days"], out["paper_days"], out["to"]) == (60, 59, 1, "2026-06-15")


def test_the_day_in_progress_counts_only_if_it_completes_the_window(monkeypatch):
    eng, _, _ = _bare()
    _with_backtest_days(eng, monkeypatch, NOW, 59)
    eng.results.refresh_fitness()
    out = eng.results.fitness_status()
    assert out["state"] == "insufficient data" and out["days"] == 58 and out["to"] == "2026-06-14"
    eng, _, _ = _bare()
    _with_backtest_days(eng, monkeypatch, NOW, 61)              # 60 complete days: today stays out
    eng.results.refresh_fitness()
    out = eng.results.fitness_status()
    assert out["state"] != "insufficient data" and out["days"] == 60 and out["to"] == "2026-06-14"


def test_sixty_paper_days_need_no_backtest():
    eng, fetcher, _ = _bare()
    for i in range(62, 0, -1):
        _record(eng, _row((NOW - pd.Timedelta(days=i)).to_pydatetime(), 10_000.0 * (1 + (62 - i) ** 2 / 10_000)))
    eng.results.refresh_fitness()
    out = eng.results.fitness_status()
    assert fetcher.calls == [] and out["backtest"] is None and out["paper_days"] == 60
    assert out["state"] != "insufficient data" and out["reason"] is None


@pytest.mark.parametrize(("fetcher", "error"), [(_Fetcher(error=ConnectionError("secret host")), "ConnectionError"),
                                                (_Fetcher(source="mock"), "simulated data")])
def test_a_failed_or_simulated_backtest_is_retried_only_after_an_hour(fetcher, error, monkeypatch):
    now = {"t": 0.0}
    monkeypatch.setattr(bot_results, "_monotonic", lambda: now["t"])
    eng, fetcher, clock = _bare(fetcher)
    eng.results.refresh_fitness()
    out = eng.results.fitness_status()
    assert out["state"] == "insufficient data" and out["backtest"]["error"] == error
    assert error in out["reason"] and "secret" not in json.dumps(out)
    now["t"] = 3599.0
    eng.results.refresh_fitness()
    clock["t"] = NOW + pd.Timedelta(days=1)          # a new day does not shorten the wait
    eng.results.refresh_fitness()
    assert len(fetcher.calls) == 1
    now["t"] = 3600.0
    eng.results.refresh_fitness()
    assert len(fetcher.calls) == 2


def test_a_refresh_already_running_is_not_repeated_and_errors_do_not_escape(monkeypatch):
    eng, _, _ = _bare()
    with eng.results._refresh_lock:
        assert eng.results.refresh_fitness() is False
    monkeypatch.setattr(eng.results, "days", lambda: 1 / 0)
    assert eng.results.refresh_fitness() is True


@pytest.mark.parametrize("changes", [{}, {"trade_quantity": 2.0}, {"sizer": "volatility"},
                                     {"position_size_pct": 40.0}, {"stop_loss_pct": 2.0},
                                     {"strategy": "rsi_macd_fuzzy"}, {"strategy": "volatility_breakout"}])
def test_the_bot_backtest_follows_the_configuration(changes):
    eng, fetcher, _ = _bare(**changes)
    eng.results.refresh_fitness()
    info = eng.results.fitness_status()["backtest"]
    assert info["error"] is None and info["days"] >= 55, info          # the warm-up takes the first days


def test_refresh_does_not_change_the_bot_orders_or_signals(tmp_path, monkeypatch):
    def run(refresh):
        eng, fetcher = _engine("", monkeypatch, k=60)
        fake = _Fetcher()
        eng.results.fetcher_factory = lambda _cfg: fake
        signals = []
        for _ in range(5):
            signals += _cycles(eng, fetcher, 1)
            if refresh:
                eng.results.refresh_fitness()
        drop = {"evaluated_at", "order"}
        return ([{k: v for k, v in s.items() if k not in drop} for s in signals],
                [(o.side, o.quantity, o.price) for o in eng.broker.orders], eng.fetcher.k, eng.cycles)

    assert len(FULL) > 60 and run(False) == run(True)


# ------------------------------------------------------------- The first long archive read
def test_views_do_not_queue_behind_the_archive_read(tmp_path, monkeypatch):
    eng, fetcher = _engine(tmp_path / "bot.db", monkeypatch)
    _cycles(eng, fetcher, 2)
    monkeypatch.setattr(bot_results, "VIEW_LOCK_WAIT", 0.01)
    with eng.results._archive_lock:                             # someone else is reading the archive
        source, book, notes = eng.results.days()
        assert source == "memory" and book.digests() and notes == [bot_results.ARCHIVE_BUSY_NOTE]
        assert eng.results.profit_view(False)["source"] == "memory"
        assert bot_results.ARCHIVE_BUSY_NOTE in eng.results.daily_view(30, False)["notes"]
    source, _, notes = eng.results.days()
    assert source == "state_db" and notes == []


def test_the_fitness_refresh_waits_for_the_archive(tmp_path, monkeypatch):
    eng, fetcher = _engine(tmp_path / "bot.db", monkeypatch)
    _cycles(eng, fetcher, 2)
    eng.results.fetcher_factory = lambda _cfg: _Fetcher()
    monkeypatch.setattr(bot_results, "VIEW_LOCK_WAIT", 0.01)
    worker = threading.Thread(target=eng.results.refresh_fitness, daemon=True)
    with eng.results._archive_lock:
        worker.start()
        worker.join(0.3)
        assert worker.is_alive() and eng.results.fitness_status()["computed_at"] is None
    worker.join(30)
    assert not worker.is_alive() and eng.results.fitness_status()["source"] == "state_db"


@pytest.mark.parametrize("changes", [{"slippage_bps": 30.0}, {"position_size_pct": 40.0},
                                     {"sizer": "volatility", "slippage_bps": 30.0}, {"trade_quantity": 2.0},
                                     {"rating_filter": "not_sell"}])
def test_the_bot_backtest_returns_are_those_of_a_direct_run(changes):
    eng, fetcher, _ = _bare(**{"fee_bps": 10.0, **changes})
    cfg = eng.cfg
    # A strategy that does not carry the configuration: the backtest must take costs and share from `cfg`.
    eng.strategy.params = replace(eng.strategy.params, fee_bps=0.0, slippage_bps=0.0, position_size_pct=100.0,
                                  rating_filter="not_sell")
    returns, info = eng.results._bot_backtest()
    data, data_info = _Fetcher().get_ohlcv_with_info("BTC-USD", "60d", "1h")
    params = replace(eng.strategy.params, initial_capital=cfg.initial_capital, fee_bps=cfg.fee_bps,
                     slippage_bps=cfg.slippage_bps, rating_filter="off",
                     position_size_pct=engine_module._share_pct(cfg.position_size_pct))
    sizer = engine_module._sizer_name(cfg)
    quantity = engine_module._fixed_quantity(cfg.trade_quantity) if sizer == "fixed" else 0
    used, spec = check_sizing("auto", quantity, sizer=sizer, risk_pct=cfg.sizer_risk_pct,
                              atr_mult=cfg.sizer_atr_mult, atr_window=cfg.sizer_atr_window)
    result = run_engine(type(eng.strategy)(params), data, backtest_bars_per_year("BTC-USD", "1h", data_info.source),
                        used, spec["trade_quantity"], "BTC-USD", volatility=spec["volatility"])
    assert returns == fitness.backtest_returns(result.equity_curve, cfg.initial_capital)
    assert info["days"] == len(returns) > 0


def test_the_temporary_fetcher_has_the_configured_source_and_fallback():
    fetcher = bot_results._temporary_fetcher(replace(Settings(), data_source="yahoo", data_fallback="yahoo"))
    assert (fetcher.source, fetcher.fallback) == ("yahoo", "yahoo")
    fetcher_without = bot_results._temporary_fetcher(replace(Settings(), data_source="mock", data_fallback=None))
    assert fetcher_without.fallback is None


# ------------------------------------------------------------- Buy & Hold of /api/profit
def _profit(rows, orders=()):
    book = fitness.DayBook(10_000)
    for stamp, price, source in rows:
        book.add({"timestamp": stamp + "T12:00:00+00:00", "equity": 10_000.0, "price": price, "data_source": source})
    return profit_response(symbol="X", source="memory", reserve=False, notes=[], initial_capital=10_000.0,
                           account=None, orders=list(orders), fee_bps=0.0, last_prices=None, digests=book.digests())


def test_buy_and_hold_never_goes_from_a_simulated_price_to_a_real_one():
    mixed = _profit([("2026-01-01", 10.0, "mock"), ("2026-01-02", 100.0, "yahoo"), ("2026-01-03", 110.0, "yahoo"),
                     ("2026-01-04", 7.0, "mock")])
    assert mixed["buy_and_hold_return_pct"] == pytest.approx(10.0) and mixed["mock_cycles"] == 2
    all_mock = _profit([("2026-01-01", 10.0, "mock"), ("2026-01-02", 12.0, "mock")])
    assert all_mock["buy_and_hold_return_pct"] == pytest.approx(20.0) and all_mock["mock_cycles"] == 2
    no_real_day = _profit([("2026-01-01", 10.0, "mock"), ("2026-01-01", 100.0, "yahoo")])
    assert no_real_day["buy_and_hold_return_pct"] is None


@pytest.mark.parametrize(("stamp", "noted"), [("2026-01-01T09:00:00+00:00", True),
                                              ("2026-01-02T09:00:00+00:00", False)])
def test_orders_older_than_the_retained_days_are_noted(stamp, noted):
    order = {"symbol": "X", "side": "BUY", "quantity": 1, "price": 100.0, "status": "filled", "timestamp": stamp}
    out = _profit([("2026-01-02", 100.0, "yahoo")], [order])
    assert (SHORTER_PERIOD_NOTE in out["notes"]) is noted


def test_daily_trades_are_counted_on_the_day_they_close():
    book = fitness.DayBook(10_000)
    for day in ("2026-01-01", "2026-01-02"):
        book.add({"timestamp": f"{day}T12:00:00+00:00", "equity": 10_000, "price": 100})
    trade = {"status": "closed", "entry_time": "2026-01-01T12:00:00+00:00", "exit_time": "2026-01-02T12:00:00+00:00"}
    rows = daily_response(symbol="X", source="memory", reserve=False, notes=[], digests=book.digests(),
                          today="2026-01-03", trades=[trade], days=30)["rows"]
    assert [r["trades"] for r in rows] == [0, 1]
