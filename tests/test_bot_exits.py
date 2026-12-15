# free signals: https://194-242-56-10.sslip.io/m/gh
"""
Strategy exits in the bot: STOP_LOSS_PCT, TAKE_PROFIT_PCT and TRAILING_PCT.

There is a single rule (`core.pipeline.EXIT_BOT_RULE`): from the closed candle after the buy's, the same
per-bar function as the backtest (`_bar_exit`: opening gap → at the open, stop and target in the same candle →
stop, trailing from the peak of the previous candles), sell at the level like a stop order already at the broker. It is the
`execution="close"` path of the event-driven backtest: with one cycle per candle bot and backtest coincide order by
order (parity test). With the defaults (stops off) the bot does not change.

Daily candles built by hand or mock, fetcher that reveals one candle per cycle (`_ReplayFetcher`), no
network.
"""

from __future__ import annotations

import json
import logging
from dataclasses import replace
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from backtest.event_driven import run_event_backtest
from config import Settings
from core.engine import TradingEngine, with_exit_levels
from core.pipeline import (
    BOT_EXIT_REASONS,
    EXIT_BOT_RULE,
    EXIT_REENTRY_TEXT,
    ExitHit,
    ExitScan,
    NoRisk,
    StrategyExits,
)
from execution.broker import PaperBroker
from strategy.quant_model import MovingAverageCrossover, StrategyParams
from strategy.rsi_macd import RsiMacdFuzzy, RsiMacdParams
from tests.conftest import FixedSignal
from tests.test_event_driven import _ReplayFetcher
from utils.data_fetcher import DataInfo, generate_mock_ohlcv

STOP_VARS = ("STOP_LOSS_PCT", "TAKE_PROFIT_PCT", "TRAILING_PCT")


@pytest.fixture(autouse=True)
def _no_stop_env(monkeypatch):
    # A developer's .env with the stops on must not change these tests (empty = off).
    for name in (*STOP_VARS, "TRAILING_CHANNEL_BARS"):
        monkeypatch.setenv(name, "")


# ------------------------------------------------------------------ Helpers
def _candles(rows, start="2024-01-01") -> pd.DataFrame:
    """Daily candles from (open, high, low, close, signal)."""
    idx = pd.date_range(start, periods=len(rows), freq="D")
    df = pd.DataFrame(rows, columns=["open", "high", "low", "close", "sig"], index=idx, dtype=float)
    df["sig"] = df["sig"].astype(int)
    df["volume"] = 1_000.0
    return df


def _cfg(**changes) -> Settings:
    base = dict(symbol="X", data_source="mock", data_interval="1d", data_period="1y", initial_capital=10_000.0,
                fee_bps=0.0, slippage_bps=10.0, position_size_pct=100.0, trade_quantity=0.0)
    return replace(Settings(), **{**base, **changes})


class Bot:
    """Engine on daily candles: `cycle(t)` = cycle right after the close of candle t."""

    def __init__(self, data, params=None, *, cfg=None, risk="none", broker=None, strategy=None, **cfg_changes):
        self.data = data
        self.now = {"t": data.index[0]}
        self.fetcher = _ReplayFetcher(data, clock=lambda: self.now["t"])
        self.cfg = cfg or _cfg(**cfg_changes)
        self.broker = broker if broker is not None else PaperBroker(
            initial_cash=self.cfg.initial_capital, fee_bps=self.cfg.fee_bps, slippage_bps=self.cfg.slippage_bps)
        if strategy is None and params is not None:
            strategy = FixedSignal(params)
        self.engine = TradingEngine(self.cfg, strategy=strategy, fetcher=self.fetcher, broker=self.broker,
                                    risk=NoRisk() if risk == "none" else risk, clock=lambda: self.now["t"])

    def cycle(self, t, *, forming=False, late=None):
        self.fetcher.t = t
        if late is not None:
            self.now["t"] = self.data.index[t] + late
        elif forming:
            self.now["t"] = self.data.index[t] + pd.Timedelta(hours=12)     # candle t still forming
        else:
            self.now["t"] = self.data.index[t] + pd.Timedelta(days=1, minutes=2)
        return self.engine.run_cycle()

    @property
    def exits_state(self):
        return self.engine.exits.to_state()


def _params(**levels) -> StrategyParams:
    return StrategyParams(short_window=1, long_window=2, fee_bps=0.0, slippage_bps=10.0, **levels)


S = 0.001                      # slippage of 10 bps
P_IN = 100 * (1 + S)           # BUY at the close 100 of candle 0


# ------------------------------------------------- 1. Identical defaults
def test_defaults_leave_the_bot_unchanged():
    cfg = Settings()
    assert (cfg.stop_loss_pct, cfg.take_profit_pct, cfg.trailing_pct) == (None, None, None)
    data = generate_mock_ohlcv("SPY", "1y", "1d")
    strat = MovingAverageCrossover(StrategyParams(short_window=5, long_window=20, fee_bps=5, slippage_bps=5))
    bot = Bot(data, strategy=strat, fee_bps=5.0, slippage_bps=5.0, symbol="SPY")
    assert bot.engine.exits is None
    assert bot.engine.status()["strategy_exits"] is None
    # Configuration without stops: the strategy built by the engine stays the same object, with the same parameters.
    assert with_exit_levels(strat, cfg) is strat
    eng = TradingEngine(replace(cfg, symbol="SPY", data_interval="1d", data_period="1y"), fetcher=bot.fetcher,
                        broker=PaperBroker(), risk=NoRisk(), clock=lambda: bot.now["t"])
    assert eng.exits is None and eng.strategy.params.stop_loss_pct is None
    assert "strategy_exits" in eng.status() and eng.status()["strategy_exits"] is None
    for t in range(19, 60):
        signal = bot.cycle(t)
        assert "strategy_exit" not in signal
    assert all(o.reason is None for o in bot.broker.orders)


def test_settings_stop_levels_reach_the_strategy_and_the_engine():
    cfg = _cfg(stop_loss_pct=5.0, take_profit_pct=10.0)
    eng = TradingEngine(cfg, fetcher=_ReplayFetcher(_candles([(1, 1, 1, 1, 0)]), clock=pd.Timestamp.now),
                        broker=PaperBroker(), risk=NoRisk())
    assert eng.strategy.params.stop_loss_pct == 5.0 and eng.strategy.params.take_profit_pct == 10.0
    assert eng.strategy.params.trailing_pct is None
    assert isinstance(eng.exits, StrategyExits) and eng.exits.enabled
    st = eng.status()["strategy_exits"]
    assert st["stop_loss_pct"] == 5.0 and st["take_profit_pct"] == 10.0 and st["trailing_pct"] is None
    assert st["rule"] == EXIT_BOT_RULE and st["trade"] is None and st["stopped"] is False
    assert st["last_exit"] is None and st["prudent_bars"] == 0 and st["note"] is None
    assert eng.status()["strategy_params"]["stop_loss_pct"] == 5.0
    # A strategy passed from outside carries its stops: same source for bot and backtest.
    eng2 = TradingEngine(_cfg(), strategy=FixedSignal(_params(trailing_pct=4.0)),
                         fetcher=_ReplayFetcher(_candles([(1, 1, 1, 1, 0)]), clock=pd.Timestamp.now),
                         broker=PaperBroker(), risk=NoRisk())
    assert eng2.exits is not None and eng2.status()["strategy_exits"]["trailing_pct"] == 4.0


def test_both_stops_on_log_an_info(caplog):
    with caplog.at_level(logging.INFO):
        TradingEngine(_cfg(stop_loss_pct=5.0, risk_stop_loss_pct=3.0),
                      fetcher=_ReplayFetcher(_candles([(1, 1, 1, 1, 0)]), clock=pd.Timestamp.now),
                      broker=PaperBroker())
    assert ("Strategy stop (STOP_LOSS_PCT, inside the candle at the level) and protections stop "
            "(RISK_STOP_LOSS_PCT, at the cycle price) both on: the one that triggers first exits first"
            ) in caplog.text


# ------------------------------------------------- 2. The rules on the bot
BASE = [(100, 101, 99, 100, 1),        # 0: BUY at the close (P_in = 100.1); lows and highs do not matter here
        (100, 102, 98, 101, 1)]        # 1: no touch


def _run(rows, upto=None, **levels):
    bot = Bot(_candles(rows), _params(**levels))
    signals = [bot.cycle(t) for t in range(len(rows) if upto is None else upto)]
    return bot, signals


def _sells(bot):
    return [o for o in bot.broker.orders if o.side == "SELL"]


def test_stop_touched_sells_at_the_level():
    bot, sig = _run(BASE + [(100, 100.5, 94, 96, 1)], stop_loss_pct=5.0)
    level = P_IN * (1 - 0.05)
    (sell,) = _sells(bot)
    assert sell.reference_price == level and sell.reason == "stop_loss"
    assert sell.price == pytest.approx(level * (1 - S), abs=1e-12)
    assert sig[2]["action"] == "SELL" and sig[2]["order"]["reason"] == "stop_loss"
    fired = sig[2]["strategy_exit"]["fired"]
    assert fired["bar"] == bot.data.index[2].isoformat() and fired["reason"] == "stop_loss"
    assert fired["level_price"] == level and fired["fill_price"] == sell.price and fired["order_id"] == sell.id
    assert sig[1]["strategy_exit"]["fired"] is None
    assert bot.engine.broker.get_position("X") == 0
    assert sig[2]["strategy_exit"]["state"]["stopped"] is True


def test_entry_bar_is_not_checked():
    # The low of the buy candle (before the buy) is below the stop: no exit.
    bot, _ = _run([(100, 101, 50, 100, 1), (100, 102, 98, 101, 1)], stop_loss_pct=5.0)
    assert _sells(bot) == [] and bot.broker.get_position("X") > 0


def test_gap_below_the_stop_sells_at_the_open():
    bot, _ = _run(BASE + [(93, 95, 92, 94, 1)], stop_loss_pct=5.0)
    (sell,) = _sells(bot)
    assert sell.reference_price == 93 and sell.reason == "stop_loss"


def test_stop_and_target_in_the_same_candle_go_to_the_stop():
    bot, sig = _run(BASE + [(100, 103, 94, 101, 1)], stop_loss_pct=5.0, take_profit_pct=2.0)
    (sell,) = _sells(bot)
    assert sell.reason == "stop_loss" and sell.reference_price == P_IN * (1 - 0.05)
    assert sig[2]["strategy_exit"]["state"]["prudent_bars"] == 1
    assert bot.engine.status()["strategy_exits"]["prudent_bars"] == 1


def test_trailing_from_the_high_of_previous_candles():
    # Peak from the highs of the previous candles (110 of candle 1): the high 120 of candle 2 does not move
    # the trailing inside the candle itself.
    rows = [(100, 101, 99, 100, 1), (101, 110, 100, 108, 1), (108, 120, 105, 106, 1)]
    bot, sig = _run(rows, trailing_pct=4.0)
    (sell,) = _sells(bot)
    assert sell.reason == "trailing_stop" and sell.reference_price == 110 * (1 - 0.04)
    assert sig[1]["strategy_exit"]["state"]["trade"]["peak"] == 110


def test_target_sells_at_take_profit():
    bot, _ = _run(BASE + [(101, 107, 100, 105, 1)], take_profit_pct=6.0)
    (sell,) = _sells(bot)
    assert sell.reason == "take_profit" and sell.reference_price == P_IN * (1 + 0.06)


def test_status_trade_levels():
    bot, _ = _run(BASE, stop_loss_pct=5.0, take_profit_pct=10.0, trailing_pct=4.0)
    st = bot.engine.status()["strategy_exits"]
    trade = st["trade"]
    assert trade["entry_price"] == P_IN and trade["entry_bar"] == bot.data.index[0].isoformat()
    assert trade["stop_level"] == P_IN * (1 - 0.05) and trade["target_level"] == P_IN * (1 + 0.10)
    assert trade["peak"] == 102 and trade["trailing_level"] == 102 * (1 - 0.04)
    assert trade["checked_through"] == bot.data.index[1].isoformat() and trade["rebuilt"] is False
    assert trade["entry_order_id"] == bot.broker.orders[0].id
    json.dumps(bot.engine.status())        # everything serializable


# ------------------------------------------------- 3. Parity bot = event-driven backtest (close)
WINDOWS = [(10, 30), (5, 20)]
LEVELS = [{"stop_loss_pct": 3.0, "take_profit_pct": 6.0}, {"trailing_pct": 4.0},
          {"stop_loss_pct": 2.0, "take_profit_pct": 2.0, "trailing_pct": 3.0},
          {"trailing_channel_bars": 10}, {"stop_loss_pct": 3.0, "trailing_channel_bars": 5}]
SIZINGS = [{"position_size_pct": 100.0, "trade_quantity": 0.0}, {"position_size_pct": 60.0, "trade_quantity": 0.0},
           {"position_size_pct": 100.0, "trade_quantity": 30.0}]
TUNED = RsiMacdParams(rsi_window=7, macd_fast=5, macd_slow=13, macd_signal=5, sto_k=9, sto_smooth=2,
                      norm_window=20, sigma=1.3, threshold=0.05)


def _strategy(kind, levels):
    common = dict(fee_bps=5, slippage_bps=5, execution="close", **levels)
    if kind == "rsi":
        return RsiMacdFuzzy(replace(TUNED, **common))
    short, long = kind
    return MovingAverageCrossover(StrategyParams(short_window=short, long_window=long, **common))


def _parity(kind, levels, sizing, data):
    strat = _strategy(kind, levels)
    cfg = _cfg(symbol="SPY", fee_bps=5.0, slippage_bps=5.0, **sizing)
    bot = Bot(data, cfg=cfg, strategy=strat)
    eng, broker = bot.engine, bot.broker
    assert eng.exits is not None
    ev = run_event_backtest(strat, data, symbol="SPY", strict=False, position_size_pct=sizing["position_size_pct"],
                            trade_quantity=sizing["trade_quantity"])
    t0 = data.index.get_loc(ev.equity_curve.index[0])
    assert eng.bars_needed == ev.metrics["signal_min_bars"]
    # The bot's equity «after the exits of candle t and before the signal order», at the close of t: it is the equity
    # of the event-driven backtest with close (recorded after protect and before the order).
    execute = eng.executor.execute
    snap = {}

    def spy(intent, **kw):
        if intent.reason not in BOT_EXIT_REASONS:
            snap.setdefault("before", (broker.cash, broker.get_position("SPY")))
        return execute(intent, **kw)

    eng.executor.execute = spy
    bot_equity, bot_bars = [], []
    for t in range(t0, len(data)):
        snap.clear()
        sent = len(broker.orders)
        signal = bot.cycle(t)
        assert signal["timestamp"] == data.index[t].isoformat() and signal["orders_blocked"] is None
        close = float(data["close"].iloc[t])
        cash, pos = snap.get("before", (broker.cash, broker.get_position("SPY")))
        bot_equity.append(cash + pos * close)
        bot_bars += [data.index[t]] * (len(broker.orders) - sent)
    np.testing.assert_allclose(ev.equity_curve.to_numpy(), bot_equity, rtol=0, atol=1e-9)
    orders = list(broker.orders)
    executed_last = len(orders) > len(ev.trades)
    assert ev.metrics["pending_order"] == (orders[-1].side if executed_last else None)
    orders, bot_bars = orders[:len(ev.trades)], bot_bars[:len(ev.trades)]
    assert bot_bars == list(ev.trades.index)
    assert [o.side for o in orders] == ev.trades["side"].tolist()
    assert [o.price for o in orders] == ev.trades["price"].tolist()
    assert [o.quantity for o in orders] == ev.trades["quantity"].tolist()
    assert [o.reason or "signal" for o in orders] == ev.trades["reason"].tolist()
    return ev


@pytest.mark.parametrize("levels", LEVELS, ids=["stop3_target6", "trailing4", "all", "channel10", "stop3_channel5"])
@pytest.mark.parametrize("kind", WINDOWS + ["rsi"], ids=["ma10_30", "ma5_20", "rsi"])
def test_bot_matches_event_backtest_with_stops(kind, levels):
    data = generate_mock_ohlcv("SPY", "1y", "1d")
    fired = 0
    # Share 60% and fixed quantity with all three levels together; with the other two together only the 100% share
    # (each bot round costs about 1.3 s of cycles).
    for sizing in SIZINGS if len(levels) == 3 else SIZINGS[:1]:
        ev = _parity(kind, levels, sizing, data)
        fired += sum(n for r, n in ev.metrics["exit_reasons"].items() if r in BOT_EXIT_REASONS)
    assert fired > 0, "no strategy exit: the test proves nothing"


# ------------------------------------------------- 4. No re-entry until the signal goes back to 0
def test_no_reentry_until_the_signal_goes_back_to_zero():
    rows = BASE + [(100, 100.5, 94, 96, 1), (96, 97, 95, 96, 1), (96, 97, 95, 96, 0), (96, 97, 95, 96, 1)]
    bot, sig = _run(rows, stop_loss_pct=5.0)
    assert sig[3]["action"] == "HOLD" and sig[3]["skipped"] == EXIT_REENTRY_TEXT.format(reason="stop loss")
    assert sig[3]["skipped"] == ("BUY not sent: after the exit for stop loss it re-enters only when the signal "
                                 "returns to 0")
    assert sig[3]["strategy_exit"]["state"]["stopped"] is True
    assert sig[4]["strategy_exit"]["state"]["stopped"] is False
    assert sig[5]["action"] == "BUY"
    assert bot.engine.status()["strategy_exits"]["stopped"] is False


def test_stopped_shows_in_status():
    bot, _ = _run(BASE + [(100, 100.5, 94, 96, 1)], stop_loss_pct=5.0)
    st = bot.engine.status()["strategy_exits"]
    assert st["stopped"] is True and st["trade"] is None
    assert st["last_exit"]["reason"] == "stop_loss" and st["last_exit"]["bar"] == bot.data.index[2].isoformat()


# 5. Candle still forming
def test_forming_candle_never_triggers_an_exit():
    rows = [(100, 101, 99, 100, 1), (100, 100.5, 90, 99, 1)]
    bot = Bot(_candles(rows), _params(stop_loss_pct=5.0))
    bot.cycle(0)
    sig = bot.cycle(1, forming=True)            # candle 1 forming with the low below the stop
    assert _sells(bot) == [] and sig["strategy_exit"]["fired"] is None
    sig = bot.cycle(1)                          # now it is closed: exit at the level
    (sell,) = _sells(bot)
    assert sell.reference_price == P_IN * 0.95 and sig["strategy_exit"]["fired"]["bar"] == bot.data.index[1].isoformat()


def test_entry_on_a_forming_candle_checks_from_the_next_one():
    # Purchase with candle 1 forming: it is the buy candle, its low does not count even once closed.
    rows = [(100, 101, 99, 100, 1), (100, 100.5, 90, 100, 1), (99, 99, 98, 99, 1)]
    bot = Bot(_candles(rows), _params(stop_loss_pct=5.0))
    bot.cycle(0, forming=True)
    sig = bot.cycle(1, forming=True)            # closed 0 (signal 1): BUY at the price of candle 1
    assert sig["action"] == "BUY"
    assert sig["strategy_exit"]["state"]["trade"]["entry_bar"] == bot.data.index[1].isoformat()
    bot.cycle(1)
    bot.cycle(2)
    assert _sells(bot) == []


# ------------------------------------------------- 6. Fallback, stale data, suspended archive, quality
class _Fallback(_ReplayFetcher):
    fallback_at: set = set()

    def get_ohlcv_with_info(self, symbol, period, interval):
        df, info = super().get_ohlcv_with_info(symbol, period, interval)
        if self.t in self.fallback_at:
            info = replace(info, requested_source="yahoo")      # mock instead of yahoo: fallback
        return df, info


ROWS6 = BASE + [(100, 100.5, 94, 96, 1), (97, 98, 96, 97, 1)]


def test_fallback_data_do_not_exit_and_do_not_advance():
    bot = Bot(_candles(ROWS6), _params(stop_loss_pct=5.0))
    bot.fetcher.__class__ = _Fallback
    bot.fetcher.fallback_at = {2}
    for t in range(2):
        bot.cycle(t)
    sig = bot.cycle(2)
    assert _sells(bot) == [] and sig["strategy_exit"]["fired"] is None
    assert sig["strategy_exit"]["state"]["trade"]["checked_through"] == bot.data.index[1].isoformat()
    sig = bot.cycle(3)                          # good data: exits on the first candle that touches (the 2nd)
    (sell,) = _sells(bot)
    assert sig["strategy_exit"]["fired"]["bar"] == bot.data.index[2].isoformat()
    assert sell.reference_price == P_IN * 0.95


def test_stale_data_do_not_exit():
    bot = Bot(_candles(ROWS6), _params(stop_loss_pct=5.0), risk=None)     # DataGuard as in the real bot
    bot.cycle(0)
    bot.cycle(1)
    sig = bot.cycle(2, late=pd.Timedelta(days=30))      # last candle 30 days stale
    assert sig["orders_blocked"] and _sells(bot) == []
    assert sig["strategy_exit"]["state"]["trade"]["checked_through"] == bot.data.index[1].isoformat()
    bot.cycle(3)
    assert len(_sells(bot)) == 1


def test_suspended_archive_does_not_exit():
    bot = Bot(_candles(ROWS6), _params(stop_loss_pct=5.0))
    bot.cycle(0)
    bot.cycle(1)
    bot.engine.state_store = SimpleNamespace(suspended="archive test.db unusable, orders suspended")
    sig = bot.cycle(2)
    assert _sells(bot) == [] and sig["strategy_exit"]["state"]["trade"]["checked_through"] == \
        bot.data.index[1].isoformat()
    bot.engine.state_store = None
    bot.cycle(3)
    assert len(_sells(bot)) == 1


def test_candle_quality_block_does_not_stop_exits():
    # Invalid candle 2 (high below the low) that touches the stop: with DATA_QUALITY_BLOCK the new BUYs are
    # suspend, the exits do not.
    rows = BASE + [(100, 93, 94, 96, 1)]
    bot = Bot(_candles(rows), _params(stop_loss_pct=5.0), data_quality_block=True)
    for t in range(3):
        sig = bot.cycle(t)
    assert sig["orders_blocked"]
    (sell,) = _sells(bot)
    assert sell.reason == "stop_loss"


# ------------------------------------------------- 7. Relay that blocks
def test_order_gate_blocks_the_exit_without_advancing():
    bot = Bot(_candles(ROWS6), _params(stop_loss_pct=5.0))
    bot.cycle(0)
    bot.cycle(1)
    bot.engine.order_gate = lambda: "reserve: the VM answers"
    sig = bot.cycle(2)
    assert _sells(bot) == [] and sig["skipped"] == "reserve: the VM answers"
    assert sig["strategy_exit"]["fired"] is None
    assert sig["strategy_exit"]["state"]["trade"]["checked_through"] == bot.data.index[1].isoformat()
    bot.engine.order_gate = None
    sig = bot.cycle(3)
    (sell,) = _sells(bot)
    assert sig["strategy_exit"]["fired"]["bar"] == bot.data.index[2].isoformat()


# ------------------------------------------------- 8. Restart
RESTART = [(100, 101, 99, 100, 0), (100, 101, 99, 100, 1), (101, 104, 100, 103, 1), (103, 109, 102, 108, 1),
           (108, 108.5, 103, 104, 1), (104, 105, 102, 103, 0), (103, 104, 102, 103, 1), (103, 112, 102, 111, 1),
           (111, 111, 99, 100, 1)]


def _continuous(levels):
    bot = Bot(_candles(RESTART), _params(**levels))
    sigs = [bot.cycle(t) for t in range(len(RESTART))]
    return bot, sigs


@pytest.mark.parametrize("cut", [2, 3, 4, 7])
def test_restart_from_status_json_matches_a_continuous_run(cut):
    levels = {"stop_loss_pct": 5.0, "take_profit_pct": 20.0, "trailing_pct": 4.0}
    ref, _ = _continuous(levels)
    assert {o.reason for o in _sells(ref)} >= {"trailing_stop"}
    first = Bot(_candles(RESTART), _params(**levels))
    for t in range(cut):
        first.cycle(t)
    # Like tools/bot_once.py: broker.json and status.json on disk, new process, last_signal reloaded.
    status = json.loads(json.dumps(first.engine.status()))
    broker = PaperBroker.from_state(json.loads(json.dumps(first.broker.to_state())))
    second = Bot(_candles(RESTART), _params(**levels), broker=broker)
    second.engine.last_signal = status["last_signal"]
    for t in range(cut, len(RESTART)):
        second.cycle(t)
    got = [(o.side, o.price, o.quantity, o.reason) for o in broker.orders]
    assert got == [(o.side, o.price, o.quantity, o.reason) for o in ref.broker.orders]
    assert second.engine.status()["strategy_exits"]["trade"] == ref.engine.status()["strategy_exits"]["trade"]


def test_restart_from_the_sqlite_archive_matches_a_continuous_run(tmp_path):
    levels = {"stop_loss_pct": 5.0, "take_profit_pct": 20.0, "trailing_pct": 4.0}
    ref, _ = _continuous(levels)
    path = tmp_path / "bot.db"

    def engine():
        bot = Bot.__new__(Bot)
        bot.data = _candles(RESTART)
        bot.now = {"t": bot.data.index[0]}
        bot.fetcher = _ReplayFetcher(bot.data, clock=lambda: bot.now["t"])
        bot.cfg = _cfg(state_db_path=str(path))
        bot.engine = TradingEngine(bot.cfg, strategy=FixedSignal(_params(**levels)), fetcher=bot.fetcher,
                                   risk=NoRisk(), clock=lambda: bot.now["t"])
        bot.broker = bot.engine.broker
        return bot

    first = engine()
    for t in range(4):
        first.cycle(t)
    first.engine.state_store.close()
    second = engine()
    assert second.engine.state_store.loaded
    assert second.engine.last_signal["strategy_exit"]["state"]["trade"] is not None
    for t in range(4, len(RESTART)):
        second.cycle(t)
    got = [(o.side, o.price, o.quantity, o.reason) for o in second.engine.broker.orders]
    assert got == [(o.side, o.price, o.quantity, o.reason) for o in ref.broker.orders]
    second.engine.state_store.close()


def test_missing_state_with_an_open_position_is_rebuilt_without_retroactive_exits(caplog):
    # Position opened by a bot without stops; candles 1 and 2 are already below the stop. The stops are turned on at
    # candle 2: no exit on past candles, check from 3, which opens below the stop → at the open.
    rows = [(100, 101, 99, 100, 1), (99, 99, 90, 92, 1), (92, 93, 89, 91, 1), (90, 91, 88, 89, 1)]
    old = Bot(_candles(rows), _params())
    old.cycle(0)
    old.cycle(1)
    bot = Bot(_candles(rows), _params(stop_loss_pct=5.0), broker=old.broker)
    bot.engine.last_signal = old.engine.last_signal
    with caplog.at_level(logging.WARNING):
        sig = bot.cycle(2)
    assert _sells(bot) == [] and sig["strategy_exit"]["state"]["trade"]["rebuilt"] is True
    assert sig["strategy_exit"]["state"]["trade"]["checked_through"] == bot.data.index[2].isoformat()
    assert bot.engine.status()["strategy_exits"]["note"]
    assert "rebuilt" in caplog.text
    bot.cycle(3)
    (sell,) = _sells(bot)
    assert sell.reference_price == 90 and sell.reason == "stop_loss"


def test_unreadable_state_is_a_warning_and_a_rebuild(caplog):
    bot = Bot(_candles(BASE + [(100, 100.5, 99, 100, 1)]), _params(stop_loss_pct=5.0))
    bot.cycle(0)
    bot.cycle(1)
    other = Bot(_candles(BASE + [(100, 100.5, 99, 100, 1)]), _params(stop_loss_pct=5.0), broker=bot.broker)
    last = json.loads(json.dumps(bot.engine.last_signal))
    last["strategy_exit"]["state"]["version"] = 99
    other.engine.last_signal = last
    with caplog.at_level(logging.WARNING):
        sig = other.cycle(2)
    assert "unreadable" in caplog.text
    assert sig["strategy_exit"]["state"]["trade"]["rebuilt"] is True


def test_bot_once_keeps_the_exit_state_in_status_json(monkeypatch, tmp_path):
    from tools import bot_once

    monkeypatch.setenv("DATA_SOURCE", "mock")
    monkeypatch.setenv("SYMBOL", "BTC-USD")
    monkeypatch.setenv("DATA_INTERVAL", "1h")
    monkeypatch.setenv("DATA_PERIOD", "60d")
    monkeypatch.setenv("STOP_LOSS_PCT", "5")
    monkeypatch.setenv("TAKE_PROFIT_PCT", "10")
    state = tmp_path / "state"
    for _ in range(2):
        assert bot_once.main(["--state-dir", str(state)]) == 0
    status = json.loads((state / "status.json").read_text())
    st = status["strategy_exits"]
    assert st["stop_loss_pct"] == 5.0 and st["take_profit_pct"] == 10.0 and st["rule"] == EXIT_BOT_RULE
    assert status["last_signal"]["strategy_exit"]["state"]["version"] == 1


# ------------------------------------------------- 9. With the protections' stop
def test_strategy_stop_comes_before_the_protection_stop_and_starts_the_loss_pause():
    # Candle 2: low below the strategy's stop (5%) and close below the protections' (3%).
    rows = BASE + [(100, 100.5, 94, 96, 1), (96, 97, 95, 96, 0), (96, 97, 95, 96, 1)]
    bot = Bot(_candles(rows), _params(stop_loss_pct=5.0), risk=None, risk_stop_loss_pct=3.0, risk_cooldown_bars=3)
    sigs = [bot.cycle(t) for t in range(len(rows))]
    (sell,) = _sells(bot)
    assert sell.reason == "stop_loss" and sigs[2]["order"]["reason"] == "stop_loss"
    assert bot.engine.protection.pause_reason == "loss"
    assert sigs[4]["action"] == "HOLD" and "pause for losing close" in (sigs[4]["skipped"] or "")


def test_protection_stop_keeps_its_own_reason():
    # Low above the strategy's stop (5%), close below the protections' (3%): risk_stop_loss.
    rows = BASE + [(100, 100.5, 96.5, 96.6, 1), (97, 98, 96, 97, 1)]
    bot = Bot(_candles(rows), _params(stop_loss_pct=5.0), risk=None, risk_stop_loss_pct=3.0)
    sigs = [bot.cycle(t) for t in range(len(rows))]
    (sell,) = _sells(bot)
    assert sell.reason == "risk_stop_loss" and sigs[2]["order"]["reason"] == "risk_stop_loss"
    assert sigs[2]["strategy_exit"]["fired"] is None
    st = bot.engine.status()["strategy_exits"]
    assert st["trade"] is None and st["stopped"] is False and st["last_exit"] is None


# ------------------------------------------------- 10. Configuration
@pytest.mark.parametrize("name, raw, text", [
    ("STOP_LOSS_PCT", "abc", "between 0 (off) and 100 (excluded)"),
    ("STOP_LOSS_PCT", "nan", "between 0 (off) and 100 (excluded)"),
    ("STOP_LOSS_PCT", "-1", "between 0 (off) and 100 (excluded)"),
    ("STOP_LOSS_PCT", "100", "between 0 (off) and 100 (excluded)"),
    ("TAKE_PROFIT_PCT", "abc", "between 0 (off) and 1000 (included)"),
    ("TAKE_PROFIT_PCT", "nan", "between 0 (off) and 1000 (included)"),
    ("TAKE_PROFIT_PCT", "-1", "between 0 (off) and 1000 (included)"),
    ("TAKE_PROFIT_PCT", "1001", "between 0 (off) and 1000 (included)"),
    ("TRAILING_PCT", "abc", "between 0 (off) and 100 (excluded)"),
    ("TRAILING_PCT", "nan", "between 0 (off) and 100 (excluded)"),
    ("TRAILING_PCT", "-1", "between 0 (off) and 100 (excluded)"),
    ("TRAILING_PCT", "100", "between 0 (off) and 100 (excluded)"),
])
def test_invalid_stop_settings_fail_at_startup(monkeypatch, name, raw, text):
    monkeypatch.setenv(name, raw)
    with pytest.raises(ValueError) as err:
        Settings()
    assert str(err.value) == f"{name} must be a finite number {text}, received {raw!r}"


@pytest.mark.parametrize("raw, value", [("", None), ("0", None), (" 0.0 ", None), ("5", 5.0), (" 2.5 ", 2.5)])
def test_zero_or_empty_means_off(monkeypatch, raw, value):
    for name in STOP_VARS:
        monkeypatch.setenv(name, raw)
    cfg = Settings()
    assert (cfg.stop_loss_pct, cfg.take_profit_pct, cfg.trailing_pct) == (value, value, value)


def test_take_profit_up_to_1000_and_programmatic_values():
    assert replace(Settings(), take_profit_pct=1000.0).take_profit_pct == 1000.0
    assert replace(Settings(), stop_loss_pct=0).stop_loss_pct is None
    with pytest.raises(ValueError, match="STOP_LOSS_PCT must be a finite number"):
        replace(Settings(), stop_loss_pct=150.0)


# ------------------------------------------------- StrategyExits alone (pure)
def test_strategy_exits_state_round_trip_and_validation():
    ex = StrategyExits(stop_loss_pct=5.0, trailing_pct=4.0)
    assert ex.enabled and not ex.stopped
    assert StrategyExits.from_params(StrategyParams()) is None
    assert StrategyExits.from_params(StrategyParams(take_profit_pct=8.0)).enabled
    bars = _candles(BASE + [(100, 100.5, 94, 96, 1)])
    ex.open_trade(entry_bar=bars.index[0].isoformat(), entry_price=P_IN, order_id="abc")
    scan = ex.scan(bars.iloc[:2])
    assert isinstance(scan, ExitScan) and scan.hit is None and scan.peak == 102
    assert ex.to_state()["trade"]["peak"] == P_IN            # scan does not change the state
    ex.commit(scan)
    scan = ex.scan(bars)
    assert scan.hit == ExitHit(bar=bars.index[2].isoformat(), price=102 * 0.96, reason="trailing_stop")
    state = json.loads(json.dumps(ex.to_state()))
    again = StrategyExits(stop_loss_pct=5.0, trailing_pct=4.0)
    again.load_state(state)
    assert again.to_state() == ex.to_state()
    for bad in ({"version": 2}, {"version": 1, "trade": 5, "stopped": False, "last_exit": None, "prudent_bars": 0},
                {"version": 1, "trade": None, "stopped": "no", "last_exit": None, "prudent_bars": 0},
                {"version": 1, "trade": None, "stopped": False, "last_exit": None, "prudent_bars": -1},
                {**state, "trade": {**state["trade"], "entry_price": float("nan")}}, [], None):
        with pytest.raises(ValueError):
            again.load_state(bad)
    assert again.to_state() == ex.to_state()                 # an invalid state changes nothing


# ------------------------------------------------- Fixes after QA and review
# 1. Never retroactive exits, not even when the state is rebuilt without closed candles.
RETRO = [(100, 101, 99, 100, 0), (100, 101, 80, 100, 0), (100, 101, 80, 100, 0), (100, 101, 80, 100, 0),
         (100, 101, 99, 100, 1), (100, 101, 99, 100, 1), (100, 101, 99, 100, 1)]


def test_rebuild_without_closed_candles_never_exits_on_candles_before_the_buy():
    # Position open (BUY at candle 4) from a bot without stops; candles 1-3 have the low below the stop.
    old = Bot(_candles(RETRO), _params())
    for t in range(5):
        old.cycle(t)
    assert old.broker.get_position("X") > 0
    bot = Bot(_candles(RETRO), _params(stop_loss_pct=5.0), broker=old.broker)
    # First cycle with only candle 0 downloaded and still forming: no closed candle.
    sig = bot.cycle(0, forming=True)
    assert sig["strategy_exit"]["state"]["trade"] is None
    sig = bot.cycle(6)
    assert _sells(bot) == [] and sig["strategy_exit"]["state"]["trade"]["checked_through"] == \
        bot.data.index[6].isoformat()


def test_scan_without_entry_bar_and_checked_through_checks_nothing():
    ex = StrategyExits(stop_loss_pct=5.0)
    bars = _candles(RETRO)
    ex.rebuild(entry_price=P_IN, order_id="abc", bars=bars.iloc[:0])
    assert ex.trade["entry_bar"] is None and ex.trade["checked_through"] is None
    scan = ex.scan(bars)
    assert scan.hit is None and scan.checked_through == bars.index[-1].isoformat()
    ex.commit(scan)
    assert ex.scan(_candles(RETRO + [(100, 101, 90, 95, 1)])).hit is not None      # then it checks the new ones


# 2. tools/bot_once.py: the exits' state goes with the account (like risk_state).
EXIT_ROWS = BASE + [(100, 100.5, 94, 96, 1), (96, 97, 95, 96, 1), (96, 97, 95, 96, 1)]


@pytest.fixture
def once(monkeypatch, tmp_path):
    from tools import bot_once

    for name, value in {"DATA_SOURCE": "mock", "SYMBOL": "X", "DATA_INTERVAL": "1d", "DATA_PERIOD": "1y",
                        "INITIAL_CAPITAL": "10000", "FEE_BPS": "0", "SLIPPAGE_BPS": "10",
                        "BOT_ENABLED": "true"}.items():
        monkeypatch.setenv(name, value)
    data = _candles(EXIT_ROWS)
    now = {"t": data.index[0]}
    fetcher = _ReplayFetcher(data, clock=lambda: now["t"])

    def engine(cfg, broker=None):
        return TradingEngine(cfg, strategy=FixedSignal(_params(stop_loss_pct=5.0)), fetcher=fetcher, broker=broker,
                             risk=NoRisk(), clock=lambda: now["t"])

    monkeypatch.setattr(bot_once, "TradingEngine", engine)
    state = tmp_path / "state"

    def run(t):
        fetcher.t = t
        now["t"] = data.index[t] + pd.Timedelta(days=1, minutes=2)
        return bot_once.main(["--state-dir", str(state)])

    def orders():
        return json.loads((state / "broker.json").read_text())["orders"]

    return SimpleNamespace(run=run, orders=orders, state=state, data=data)


def test_bot_once_failed_cycle_after_the_exit_keeps_the_exit_state(once, monkeypatch):
    assert once.run(0) == 0 and once.run(1) == 0
    with monkeypatch.context() as m:
        m.setattr(TradingEngine, "_risk_context", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("broken")))
        assert once.run(2) == 1                     # exit executed, then the cycle fails
    sells = [o for o in once.orders() if o["side"] == "SELL"]
    assert len(sells) == 1 and sells[0]["reason"] == "stop_loss"
    status = json.loads((once.state / "status.json").read_text())
    st = status["last_signal"]["strategy_exit"]
    assert st["state"]["stopped"] is True and st["state"]["trade"] is None and st["fired"] is None
    assert once.run(3) == 0                         # signal still at 1: no re-entry
    assert [o["side"] for o in once.orders()] == ["BUY", "SELL"]


def test_bot_once_unsaved_broker_keeps_the_previous_exit_state(once, monkeypatch):
    assert once.run(0) == 0 and once.run(1) == 0
    real = PaperBroker.to_state
    calls = {"n": 0}

    def flaky(self):
        calls["n"] += 1
        if calls["n"] > 1:                          # the first is the loaded state, before the cycle
            raise ValueError("broken state")
        return real(self)

    with monkeypatch.context() as m:
        m.setattr(PaperBroker, "to_state", flaky)
        assert once.run(2) == 1                     # exit only in memory: broker.json stays as before
    assert [o["side"] for o in once.orders()] == ["BUY"]
    assert once.run(3) == 0                         # the exit on candle 2 is not skipped
    sells = [o for o in once.orders() if o["side"] == "SELL"]
    assert len(sells) == 1 and sells[0]["reason"] == "stop_loss"
    assert sells[0]["reference_price"] == P_IN * 0.95


def test_bot_once_unsaved_broker_shows_the_saved_exit_state_in_status(once, monkeypatch):
    # broker.json not rewritten after an exit: `strategy_exits` at the top also shows the state that gets saved (trade
    # open, not stopped), not the in-memory one with an exit order that does not exist on disk.
    assert once.run(0) == 0 and once.run(1) == 0
    real = PaperBroker.to_state
    calls = {"n": 0}

    def flaky(self):
        calls["n"] += 1
        if calls["n"] > 1:
            raise ValueError("broken state")
        return real(self)

    with monkeypatch.context() as m:
        m.setattr(PaperBroker, "to_state", flaky)
        assert once.run(2) == 1
    status = json.loads((once.state / "status.json").read_text())
    assert status["broker_saved"] is False
    st = status["strategy_exits"]
    assert st["trade"] is not None and st["stopped"] is False and st["last_exit"] is None
    assert st["trade"] == {**st["trade"], "entry_price": P_IN, "stop_level": P_IN * 0.95}
    assert st["trade"]["checked_through"] == once.data.index[1].isoformat()
    assert status["last_signal"]["strategy_exit"]["state"]["trade"]["entry_order_id"] == st["trade"]["entry_order_id"]


def test_bot_once_without_saved_signal_keeps_the_rebuilt_exit_state(once, monkeypatch):
    # status.json lost (last_signal null) with the position open: the first cycle rebuilds the state (no
    # retroactive exit). If the cycle then fails, the rebuilt state is saved anyway with the account: the cycle
    # after checks the next candle instead of rebuilding again and skipping it.
    assert once.run(0) == 0 and once.run(1) == 0
    path = once.state / "status.json"
    saved = json.loads(path.read_text())
    saved["last_signal"] = None
    path.write_text(json.dumps(saved))
    with monkeypatch.context() as m:
        m.setattr(TradingEngine, "_risk_context", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("broken")))
        assert once.run(2) == 1                     # candle 2 below the stop but already past: it is rebuilt
    assert [o["side"] for o in once.orders()] == ["BUY"]
    status = json.loads(path.read_text())
    trade = status["last_signal"]["strategy_exit"]["state"]["trade"]
    assert trade["rebuilt"] is True and trade["checked_through"] == once.data.index[2].isoformat()
    assert once.run(3) == 0                         # candle 3 touches the stop: it is checked and the bot exits
    sells = [o for o in once.orders() if o["side"] == "SELL"]
    assert len(sells) == 1 and sells[0]["reason"] == "stop_loss"
    assert sells[0]["reference_price"] == P_IN * 0.95
    status = json.loads(path.read_text())
    assert status["last_signal"]["strategy_exit"]["state"]["stopped"] is True
    assert once.run(4) == 0                         # signal still at 1: no re-entry
    assert [o["side"] for o in once.orders()] == ["BUY", "SELL"]


# 3. /api/status before the first cycle shows the saved state.
def test_status_before_the_first_cycle_shows_the_saved_state():
    bot, _ = _run(BASE, stop_loss_pct=5.0)
    saved = json.loads(json.dumps(bot.engine.last_signal))
    other = Bot(_candles(BASE), _params(stop_loss_pct=5.0), broker=bot.broker)
    other.engine.last_signal = saved
    st = other.engine.status()["strategy_exits"]
    assert st["trade"] == bot.engine.status()["strategy_exits"]["trade"] and st["trade"] is not None
    assert other.engine.status()["strategy_exits"] == st        # idempotent


def test_status_during_the_first_cycle_never_reloads_an_old_state(monkeypatch):
    # /api/status (event loop thread) sees the state not yet loaded and stops; meanwhile the first cycle
    # (asyncio.to_thread) loads the state and exits. When the request resumes it must not reload the saved
    # last_signal: the state would go back to before the exit (TypeError on last_exit, stopped=False, re-entry possible).
    import threading

    from core import pipeline

    rows = BASE + [(100, 100.5, 94, 96, 1), (96, 97, 95, 96, 1)]
    first = Bot(_candles(rows), _params(stop_loss_pct=5.0))
    first.cycle(0)
    first.cycle(1)
    saved = json.loads(json.dumps(first.engine.last_signal))
    broker = PaperBroker.from_state(json.loads(json.dumps(first.broker.to_state())))
    bot = Bot(_candles(rows), _params(stop_loss_pct=5.0), broker=broker)
    bot.engine.last_signal = saved

    go, entered = threading.Event(), threading.Event()
    real_load = TradingEngine._load_exits
    real_commit = pipeline.StrategyExits.commit_exit

    def slow_load(self):
        if threading.current_thread().name == "api":
            entered.set()                           # the status request has already seen «not loaded»
            go.wait(5)
        return real_load(self)

    def commit_then_status(self, scan, order):
        real_commit(self, scan, order)
        go.set()                                    # the request resumes right after the exit
        api.join(5)

    monkeypatch.setattr(TradingEngine, "_load_exits", slow_load)
    monkeypatch.setattr(pipeline.StrategyExits, "commit_exit", commit_then_status)
    seen = {}
    api = threading.Thread(target=lambda: seen.update(st=bot.engine.status()["strategy_exits"]), name="api")
    api.start()
    assert entered.wait(5)                          # the request is stopped before the loading
    sig = bot.cycle(2)
    go.set()
    api.join(5)
    assert not api.is_alive()
    assert sig["strategy_exit"]["fired"]["reason"] == "stop_loss"
    assert bot.engine.exits.stopped is True and bot.engine.exits.trade is None
    assert bot.engine.exits.last_exit is not None
    monkeypatch.setattr(pipeline.StrategyExits, "commit_exit", real_commit)
    bot.cycle(3)                                    # signal still at 1: no re-entry
    assert [o.side for o in broker.orders] == ["BUY", "SELL"]
    assert bot.engine.status()["strategy_exits"]["stopped"] is True


# 4. status() reads the trade only once (the cycle may close it in the meantime).
def test_status_reads_the_trade_once():
    class Flaky(StrategyExits):
        reads = 0

        @property
        def trade(self):
            Flaky.reads += 1
            return self._t if Flaky.reads == 1 else None

        @trade.setter
        def trade(self, value):
            self._t = value

    ex = Flaky(stop_loss_pct=5.0)
    ex._t = {"entry_order_id": "a", "entry_bar": None, "entry_price": P_IN, "peak": P_IN,
             "checked_through": None, "rebuilt": False}
    Flaky.reads = 0
    assert ex.status()["trade"]["stop_level"] == P_IN * 0.95


# 5. conftest also empties the bot's stop variables.
def test_conftest_empties_the_bot_stop_variables():
    import os

    for name in (*STOP_VARS, "TRAILING_CHANNEL_BARS", "RATING_FILTER"):
        assert name in os.environ
    import subprocess
    import sys
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent
    code = ("import os, runpy, sys; sys.path.insert(0, sys.argv[1])\n"
            "runpy.run_path(os.path.join(sys.argv[1], 'tests', 'conftest.py'))\n"
            "print([os.environ.get(n) for n in sys.argv[2:]])\n")
    names = (*STOP_VARS, "TRAILING_CHANNEL_BARS", "RATING_FILTER")
    env = {k: v for k, v in os.environ.items() if k not in names}
    env.update({n: "5" for n in names})
    out = subprocess.run([sys.executable, "-c", code, str(root), *names], capture_output=True, text=True,
                         check=True, env=env).stdout.strip()
    assert out == "['', '', '', '', '']"


# ------------------------------------------------- Channel trailing in the bot
# Entry at the close of candle 0 (P_IN); check from candle 1. With N = 3 the channel exists from candle 3:
#   floor_3 = min(99, 98, 100) = 98, floor_4 = 98, floor_5 = 100, floor_6 = min(101, 102, 103) = 101.
CHANNEL_ROWS = [(100, 101, 99, 100, 1), (100, 102, 98, 101, 1), (101, 104, 100, 103, 1), (103, 106, 101, 105, 1),
                (105, 108, 102, 107, 1), (107, 109, 103, 106, 1), (106, 107, 99, 100, 1), (100, 101, 98, 99, 0)]


def test_channel_by_hand_in_the_bot():
    bot, sig = _run(CHANNEL_ROWS, upto=6, trailing_channel_bars=3)
    assert _sells(bot) == []
    st = bot.engine.status()["strategy_exits"]
    assert st["trailing_channel_bars"] == 3 and st["trade"]["channel_level"] == 100.0     # max(98, 100) at candle 5
    assert sig[2]["strategy_exit"]["state"]["trade"]["channel"] is None                   # channel not yet defined
    assert sig[3]["strategy_exit"]["state"]["trade"]["channel"] == 98.0
    assert sig[5]["strategy_exit"]["state"]["trade"]["channel"] == 100.0
    json.dumps(bot.engine.status())
    last = bot.cycle(6)                                    # level 101: candle 6 opens at 106 and touches 99
    (sell,) = _sells(bot)
    assert sell.reason == "trailing_channel" and sell.reference_price == 101.0
    assert sell.price == pytest.approx(101.0 * (1 - S), abs=1e-12)
    assert last["strategy_exit"]["fired"]["reason"] == "trailing_channel"
    assert last["strategy_exit"]["state"]["stopped"] is True and last["strategy_exit"]["state"]["trade"] is None


def test_channel_off_leaves_the_exit_contract_as_before():
    # Exits off: no new key in the state, in the trade or in status().
    bot, sig = _run(BASE, stop_loss_pct=5.0)
    st = bot.engine.status()["strategy_exits"]
    assert set(st) == {"stop_loss_pct", "take_profit_pct", "trailing_pct", "rule", "trade", "stopped", "last_exit",
                       "prudent_bars", "note"}
    assert set(st["trade"]) == {"entry_order_id", "entry_bar", "entry_price", "stop_level", "target_level",
                                "trailing_level", "peak", "checked_through", "rebuilt"}
    assert set(sig[1]["strategy_exit"]["state"]["trade"]) == {"entry_order_id", "entry_bar", "entry_price", "peak",
                                                                "checked_through", "rebuilt"}
    assert "trailing_channel" in BOT_EXIT_REASONS


def test_channel_state_round_trip_and_old_state():
    ex = StrategyExits(trailing_channel_bars=3)
    assert ex.enabled and ex.trailing_channel_bars == 3 and StrategyExits.from_params(
        StrategyParams(trailing_channel_bars=4)).trailing_channel_bars == 4
    bars = _candles(CHANNEL_ROWS)
    ex.open_trade(entry_bar=bars.index[0].isoformat(), entry_price=P_IN, order_id="abc")
    assert ex.trade["channel"] is None
    scan = ex.scan(bars.iloc[:6])
    assert scan.hit is None and scan.channel == 100.0
    assert ex.to_state()["trade"]["channel"] is None          # scan does not change the state
    ex.commit(scan)
    assert ex.to_state()["trade"]["channel"] == 100.0
    state = json.loads(json.dumps(ex.to_state()))
    again = StrategyExits(trailing_channel_bars=3)
    again.load_state(state)
    assert again.to_state() == ex.to_state() and again.status()["trade"]["channel_level"] == 100.0
    # The level does not fall: after the restore candle 6 (floor 101) takes it to 101 and it triggers.
    scan = again.scan(bars.iloc[:7])
    assert scan.hit == ExitHit(bar=bars.index[6].isoformat(), price=101.0, reason="trailing_channel")
    # Earlier state (without the `channel` key, same version): the channel restarts from those of the new candles.
    old = {**state, "trade": {k: v for k, v in state["trade"].items() if k != "channel"}}
    fresh = StrategyExits(trailing_channel_bars=3)
    fresh.load_state(old)
    assert fresh.trade["channel"] is None and fresh.to_state()["version"] == 1
    assert fresh.scan(bars.iloc[:7]).hit is not None
    # Exits without a channel that read a state with the key: keep it as it is.
    legacy = StrategyExits(stop_loss_pct=5.0)
    legacy.load_state(state)
    assert legacy.to_state()["trade"]["channel"] == 100.0
    for bad in (-1, 0, "x", True, float("nan")):
        with pytest.raises(ValueError):
            again.load_state({**state, "trade": {**state["trade"], "channel": bad}})
    assert again.to_state() == ex.to_state()


def test_restored_channel_level_does_not_go_down_when_the_new_floor_is_lower():
    # State restored with the level at 100; the candles the bot rereads have a lower channel (90): the level
    # does not fall and candle 3, which drops to 99.5, exits at 100 (with a level at 90 it would not exit).
    rows = [(100, 101, 90, 100, 1), (100, 101, 90, 100, 1), (100, 101, 90, 100, 1), (100, 101, 99.5, 100, 1)]
    bars = _candles(rows)
    ex = StrategyExits(trailing_channel_bars=3)
    ex.open_trade(entry_bar=bars.index[0].isoformat(), entry_price=P_IN, order_id="abc")
    state = ex.to_state()
    state["trade"]["channel"] = 100.0
    state["trade"]["checked_through"] = bars.index[2].isoformat()      # candles 0-2 are already checked
    restored = StrategyExits(trailing_channel_bars=3)
    restored.load_state(state)
    scan = restored.scan(bars)
    assert scan.hit == ExitHit(bar=bars.index[3].isoformat(), price=100.0, reason="trailing_channel")
    # Without the saved level (None) the same candle does not exit: the channel is 90.
    state["trade"]["channel"] = None
    fresh = StrategyExits(trailing_channel_bars=3)
    fresh.load_state(state)
    assert fresh.scan(bars).hit is None


def test_channel_rebuild_uses_the_floors_after_the_order():
    ex = StrategyExits(trailing_channel_bars=3)
    bars = _candles(CHANNEL_ROWS)
    # Order executed during candle 1: the candles started after are 2…5; floor 2 = NaN, 98, 98, 100.
    ex.rebuild(entry_price=P_IN, order_id="abc", bars=bars.iloc[:6], entry_time=(bars.index[1] + pd.Timedelta(hours=3)).isoformat())
    assert ex.trade["channel"] == 100.0
    # Order time unknown: the channel is not known (None) and restarts from the new candles.
    unknown = StrategyExits(trailing_channel_bars=3)
    unknown.rebuild(entry_price=P_IN, order_id="abc", bars=bars.iloc[:6])
    assert unknown.trade["channel"] is None
    off = StrategyExits(stop_loss_pct=5.0)
    off.rebuild(entry_price=P_IN, order_id="abc", bars=bars.iloc[:6], entry_time=bars.index[1].isoformat())
    assert "channel" not in off.trade


def test_settings_channel_reaches_the_strategy(monkeypatch):
    assert Settings().trailing_channel_bars is None
    monkeypatch.setenv("TRAILING_CHANNEL_BARS", " 20 ")
    cfg = Settings()
    assert cfg.trailing_channel_bars == 20
    eng = TradingEngine(replace(cfg, symbol="X", data_source="mock", data_interval="1d", data_period="1y"),
                        fetcher=_ReplayFetcher(_candles([(1, 1, 1, 1, 0)]), clock=pd.Timestamp.now),
                        broker=PaperBroker(), risk=NoRisk())
    assert eng.strategy.params.trailing_channel_bars == 20
    assert eng.exits is not None and eng.exits.enabled and eng.exits.trailing_channel_bars == 20
    assert eng.status()["strategy_exits"]["trailing_channel_bars"] == 20
    assert eng.status()["strategy_params"]["trailing_channel_bars"] == 20
    assert replace(Settings(), trailing_channel_bars=7).trailing_channel_bars == 7
    # With the strategy's other stops: all reach the parameters.
    both = _cfg(stop_loss_pct=5.0, trailing_channel_bars=8)
    strat = with_exit_levels(MovingAverageCrossover(StrategyParams()), both)
    assert (strat.params.stop_loss_pct, strat.params.trailing_channel_bars) == (5.0, 8)
    assert with_exit_levels(MovingAverageCrossover(StrategyParams()), Settings()) is not None


@pytest.mark.parametrize("raw", ["1", "201", "2.5", "x", "0", "-3", "1e1", " 5 5 ", "²", "①"])
def test_invalid_channel_setting_fails_at_startup(monkeypatch, raw):
    monkeypatch.setenv("TRAILING_CHANNEL_BARS", raw)
    with pytest.raises(ValueError) as err:
        Settings()
    assert str(err.value) == f"TRAILING_CHANNEL_BARS must be an integer between 2 and 200 (empty = off), received {raw!r}"


@pytest.mark.parametrize("raw", ["", "   ", None])
def test_empty_channel_setting_is_off(monkeypatch, raw):
    monkeypatch.setenv("TRAILING_CHANNEL_BARS", raw or "")
    assert replace(Settings(), trailing_channel_bars=raw).trailing_channel_bars is None
    for bad in (True, 2.5, 1, 201):
        with pytest.raises(ValueError, match="TRAILING_CHANNEL_BARS must be an integer between 2 and 200"):
            replace(Settings(), trailing_channel_bars=bad)


@pytest.fixture
def once_channel(monkeypatch, tmp_path):
    from tools import bot_once

    for name, value in {"DATA_SOURCE": "mock", "SYMBOL": "X", "DATA_INTERVAL": "1d", "DATA_PERIOD": "1y",
                        "INITIAL_CAPITAL": "10000", "FEE_BPS": "0", "SLIPPAGE_BPS": "10",
                        "BOT_ENABLED": "true"}.items():
        monkeypatch.setenv(name, value)
    data = _candles(CHANNEL_ROWS)
    now = {"t": data.index[0]}
    fetcher = _ReplayFetcher(data, clock=lambda: now["t"])

    def engine(cfg, broker=None):
        return TradingEngine(cfg, strategy=FixedSignal(_params(trailing_channel_bars=3)), fetcher=fetcher,
                             broker=broker, risk=NoRisk(), clock=lambda: now["t"])

    monkeypatch.setattr(bot_once, "TradingEngine", engine)
    state = tmp_path / "state"

    def run(t):
        fetcher.t = t
        now["t"] = data.index[t] + pd.Timedelta(days=1, minutes=2)
        return bot_once.main(["--state-dir", str(state)])

    return SimpleNamespace(run=run, state=state,
                           orders=lambda: json.loads((state / "broker.json").read_text())["orders"])


def test_bot_once_keeps_the_channel_across_runs(once_channel):
    for t in range(6):
        assert once_channel.run(t) == 0
    status = json.loads((once_channel.state / "status.json").read_text())
    assert status["last_signal"]["strategy_exit"]["state"]["trade"]["channel"] == 100.0
    assert status["strategy_exits"]["trailing_channel_bars"] == 3
    assert status["strategy_exits"]["trade"]["channel_level"] == 100.0
    assert once_channel.run(6) == 0                           # new process: the level 100 rises to 101 and triggers
    sells = [o for o in once_channel.orders() if o["side"] == "SELL"]
    assert len(sells) == 1 and sells[0]["reason"] == "trailing_channel" and sells[0]["reference_price"] == 101.0
