"""
Stop loss, take profit and trailing stop in the event-driven backtest.

Same rules as the vectorized one (`_bar_exit` of strategy/quant_model.py, the same function):
* `next_open`: at the open of t the decision of t−1 is executed; if in position bar t is checked
  (on the entry bar no gap at the open and stop at min(level, open)); the exit is a SELL at
  level X through the broker (executed X·(1 − s), with commission, reason stop_loss / take_profit /
  trailing_stop); then equity at the close; then the decision of t.
* `close`: the check starts from the bar after the order, gap included.
* No re-entry until the signal goes back to 0; `pending_order` like the vectorized one.
Parity: same trades, same reasons, prices equal to the bit, equity within 1e-9 after the known correction.
"""

import itertools

import numpy as np
import pandas as pd
import pytest

from backtest.event_driven import parity_report, run_event_backtest
from core.pipeline import NoRisk, RiskDecision, Target
from strategy.quant_model import MovingAverageCrossover, StrategyParams
from tests.conftest import FixedSignal
from tests.test_exits import BASE, _frame, _with
from tests.test_lens import AMBIGUOUS, TARGET_FIRST, _lens, _synthetic_lens
from utils.data_fetcher import generate_mock_ohlcv

_CACHE: dict = {}


def _mock(name: str) -> pd.DataFrame:
    if name not in _CACHE:
        if name == "spy":
            _CACHE[name] = generate_mock_ohlcv("SPY", "2y", "1d")
        elif name == "vol":
            _CACHE[name] = generate_mock_ohlcv("VOL", "2y", "1d", sigma=1.0, seed=7)
        else:
            _CACHE[name] = generate_mock_ohlcv("BTC-USD", "5d", "5m")
    return _CACHE[name].copy()


def _fixed(**params) -> FixedSignal:
    params.setdefault("fee_bps", 0)
    return FixedSignal(StrategyParams(short_window=1, long_window=2, **params))


def _ev(rows=BASE, **params):
    return run_event_backtest(_fixed(**params), _frame(rows), bars_per_year=252, strict=False)


def _rows(res) -> list[tuple]:
    """(bar, side, price, reason) of the trades, with the bar as the position in the candles."""
    idx = _frame(BASE).index
    return [(idx.get_loc(ts), side, round(price, 6), reason)
            for ts, side, price, reason in zip(res.trades.index, res.trades["side"], res.trades["price"],
                                               res.trades["reason"])]


def _same_as_vectorized(rows, lens=None, **params):
    strat = _fixed(**params)
    data = _frame(rows)
    ev = run_event_backtest(strat, data, bars_per_year=252, strict=False, lens=lens)
    vec = strat.backtest(data, bars_per_year=252, lens=lens)
    assert list(ev.trades.index) == list(vec.trades.index)
    assert ev.trades["side"].tolist() == vec.trades["side"].tolist()
    assert ev.trades["reason"].tolist() == vec.trades["reason"].tolist()
    np.testing.assert_array_equal(ev.trades["price"].to_numpy(), vec.trades["price"].to_numpy())
    assert ev.metrics["pending_order"] == vec.metrics["pending_order"]
    return ev


# Built candles
def test_stop_hit_exits_at_stop_price():
    ev = _same_as_vectorized(_with(3, (101.0, 101.0, 94.0, 96.0)), stop_loss_pct=5)
    assert _rows(ev) == [(2, "BUY", 100.0, "signal"), (3, "SELL", 95.0, "stop_loss")]
    np.testing.assert_allclose(ev.equity_curve.to_numpy(), [10_000, 10_000, 10_100, 9_500, 9_500, 9_500])
    assert list(ev.positions) == [0, 0, 1, 0, 0, 0]
    assert ev.metrics["exit_reasons"] == {"signal": 0, "stop_loss": 1, "take_profit": 0, "trailing_stop": 0,
                                          "risk_stop_loss": 0}
    assert ev.round_trips["exit_reason"].tolist() == ["stop_loss"]
    assert ev.broker_state["orders"][-1]["side"] == "SELL"
    assert ev.broker_state["orders"][-1]["timestamp"] == _frame(BASE).index[3].isoformat()


def test_gap_below_stop_exits_at_open():
    ev = _same_as_vectorized(_with(3, (90.0, 91.0, 89.0, 90.5)), stop_loss_pct=5)
    assert _rows(ev)[-1] == (3, "SELL", 90.0, "stop_loss")


def test_stop_and_target_in_the_same_bar_take_the_stop():
    ev = _same_as_vectorized(_with(3, AMBIGUOUS), stop_loss_pct=5, take_profit_pct=5)
    assert _rows(ev)[-1] == (3, "SELL", 95.0, "stop_loss")


def test_lens_with_target_first_takes_the_target():
    ev = _same_as_vectorized(_with(3, AMBIGUOUS), lens=_lens(TARGET_FIRST), stop_loss_pct=5, take_profit_pct=5)
    assert _rows(ev)[-1] == (3, "SELL", 105.0, "take_profit")
    assert ev.metrics["lens"] == {"used": True, "ambiguous_bars": 1, "resolved": 1, "unresolved": 0}


def test_target_and_trailing():
    _same_as_vectorized(_with(3, (101.0, 106.0, 100.0, 104.0)), take_profit_pct=5)
    ev = _same_as_vectorized(_with(3, (101.0, 101.5, 98.0, 99.0)), trailing_pct=3)
    assert _rows(ev)[-1] == (3, "SELL", round(102 * 0.97, 6), "trailing_stop")


def test_stop_on_the_entry_bar_is_a_same_bar_round_trip():
    ev = _same_as_vectorized(_with(2, (100.0, 101.0, 94.0, 96.0)), stop_loss_pct=5, fee_bps=10, slippage_bps=10)
    assert [r[:2] + (r[3],) for r in _rows(ev)] == [(2, "BUY", "signal"), (2, "SELL", "stop_loss")]
    assert ev.trades["price"].tolist() == pytest.approx([100.0 * 1.001, 100.0 * 1.001 * 0.95 * 0.999], rel=1e-14)
    assert list(ev.positions) == [0, 0, 0, 0, 0, 0]
    rt = ev.round_trips
    assert rt["exit_reason"].tolist() == ["stop_loss"] and rt["entry_time"].iloc[0] == rt["exit_time"].iloc[0]
    assert rt["pnl"].sum() == pytest.approx(ev.equity_curve.iloc[-1] - 10_000.0, abs=1e-9)


def test_no_reentry_until_the_signal_resets_and_pending_matches():
    # Stop at bar 3 with the signal still at 1 until the end: no re-entry, no pending BUY.
    rows = [(100.0, 101.0, 99.0, 100.0, 0), (100.0, 101.0, 99.0, 100.0, 1), (100.0, 102.0, 99.0, 101.0, 1),
            (101.0, 101.0, 94.0, 96.0, 1), (96.0, 97.0, 95.0, 96.0, 1), (96.0, 97.0, 95.0, 96.0, 1)]
    ev = _same_as_vectorized(rows, stop_loss_pct=5)
    assert [r[1] for r in _rows(ev)] == ["BUY", "SELL"] and ev.metrics["pending_order"] is None
    assert ev.skipped.empty
    # The signal goes back to 0 at bar 4 and to 1 at 5 (the last): pending BUY, like the vectorized one.
    rows[4] = rows[4][:4] + (0,)
    ev = _same_as_vectorized(rows, stop_loss_pct=5)
    assert ev.metrics["pending_order"] == "BUY"
    # Signal at 0 on 3 and at 1 again on 4: re-entry on 5.
    rows = [list(r) for r in rows]
    rows[3][4], rows[4][4], rows[5][4] = 0, 1, 1
    rows.append([96.0, 97.0, 95.0, 96.0, 1])
    rows = [tuple(r) for r in rows]
    data = _frame(rows)
    strat = _fixed(stop_loss_pct=5)
    ev = run_event_backtest(strat, data, bars_per_year=252, strict=False)
    vec = strat.backtest(data, bars_per_year=252)
    assert list(ev.trades.index) == list(vec.trades.index) and ev.trades["side"].tolist() == ["BUY", "SELL", "BUY"]


def test_signal_exit_bar_is_not_checked():
    # Signal at 0 on bar 4 -> SELL at the open of 5 (99); the low of 5 (80) comes after the sell.
    ev = _same_as_vectorized(_with(5, (99.0, 99.5, 80.0, 81.0)), stop_loss_pct=5)
    assert _rows(ev)[-1] == (5, "SELL", 99.0, "signal")
    assert ev.metrics["exit_reasons"]["signal"] == 1


def test_close_execution_checks_from_the_bar_after_the_order_with_gap():
    # With `close` it buys at the close of bar 1 (100): bar 2 is the first checked, gap included.
    ev = _same_as_vectorized(_with(2, (90.0, 101.0, 89.0, 96.0)), stop_loss_pct=5, execution="close")
    assert _rows(ev) == [(1, "BUY", 100.0, "signal"), (2, "SELL", 90.0, "stop_loss")]
    # Equity of bar 1 recorded before the BUY at the close, exit on 2 before the close: never in position
    # at a record, like the vectorized `in_market` (trade in the same bar as the return).
    assert list(ev.positions) == [0, 0, 0, 0, 0, 0]
    ev = _same_as_vectorized(_with(2, (100.0, 106.0, 94.0, 100.0)), stop_loss_pct=5, take_profit_pct=5,
                             execution="close", lens=_lens([(pd.Timestamp("2024-01-03"), 106, 100),
                                                            (pd.Timestamp("2024-01-03 00:05"), 101, 94)]))
    assert _rows(ev)[-1] == (2, "SELL", 105.0, "take_profit")


def test_fee_and_slippage_on_stop_exits():
    ev = _same_as_vectorized(_with(3, (101.0, 101.0, 94.0, 96.0)), stop_loss_pct=5, fee_bps=10, slippage_bps=20)
    buy, sell = ev.trades["price"].tolist()
    assert [buy, sell] == pytest.approx([100.0 * 1.002, 100.0 * 1.002 * 0.95 * 0.998], rel=1e-14)
    assert ev.trades["fee"].iloc[1] == pytest.approx(ev.trades["quantity"].iloc[1] * sell * 0.001)


def test_fixed_quantity_with_stops():
    ev = run_event_backtest(_fixed(stop_loss_pct=5), _frame(_with(3, (101.0, 101.0, 94.0, 96.0))),
                            trade_quantity=3, bars_per_year=252, strict=False)
    assert ev.trades["quantity"].tolist() == [3.0, 3.0] and ev.trades["reason"].tolist() == ["signal", "stop_loss"]
    assert ev.broker_state["positions"].get("ASSET", 0.0) == 0.0


def test_stop_exits_bypass_the_risk_manager():
    class BlockAll(NoRisk):
        def review(self, target, context):
            return RiskDecision(target=None, blocked="stopped")

    # Risk stops the signal orders, not the protective exit (a stop order already at the broker).
    class BlockSells(NoRisk):
        def review(self, target, context):
            if target is not None and target.weight == 0:
                return RiskDecision(target=None, blocked="sales stopped")
            return RiskDecision(target=target)

    rows = _with(3, (101.0, 101.0, 94.0, 96.0))
    ev = run_event_backtest(_fixed(stop_loss_pct=5), _frame(rows), risk=BlockSells(), bars_per_year=252,
                            strict=False)
    assert ev.trades["reason"].tolist() == ["signal", "stop_loss"]
    ev = run_event_backtest(_fixed(stop_loss_pct=5), _frame(rows), risk=BlockAll(), bars_per_year=252,
                            strict=False)
    assert ev.trades.empty


# ------------------------------------------------------------ Parity on the grid
LEVELS = {"sl": {"stop_loss_pct": 1.5}, "tp": {"take_profit_pct": 2.0}, "trailing": {"trailing_pct": 1.0},
          "all": {"stop_loss_pct": 2.0, "take_profit_pct": 3.0, "trailing_pct": 1.5}}
GRID = list(itertools.product(LEVELS, ("next_open", "close"), (0.0, 5.0, 100.0, 500.0), (0.0, 20.0),
                              (100, 50, 30)))
# On the 1440 5-minute candles a reduced grid (the event-driven backtest is one cycle per bar).
SMALL_GRID = list(itertools.product(LEVELS, ("next_open", "close"), (0.0, 500.0), (0.0, 20.0), (100, 30)))


@pytest.mark.parametrize("dataset, scale", [("spy", 1.0), ("btc", 0.1)])
def test_parity_with_stops_on_the_grid(dataset, scale):
    # Reduced levels in % on the 5-minute candles (BTC), which move less than the daily ones.
    data = _mock(dataset)
    worst = 0.0
    reasons = set()
    for level, execution, fee, slip, pct in (GRID if dataset == "spy" else SMALL_GRID):
        strat = MovingAverageCrossover(StrategyParams(short_window=5, long_window=20, fee_bps=fee,
                                                      slippage_bps=slip, execution=execution,
                                                      **{k: v * scale for k, v in LEVELS[level].items()}))
        rep = parity_report(strat, data, position_size_pct=pct, bars_per_year=252, strict=False)
        case = (level, execution, fee, slip, pct)
        assert rep["trades"]["vectorized"] >= 4, case
        assert rep["same_trades"] and rep["same_reasons"] and rep["same_pending"], case
        assert rep["max_price_diff"] == 0.0, case                      # prices equal to the bit
        assert rep["max_equity_rel_diff"] <= 1e-9, (case, rep["max_equity_rel_diff"])
        assert 0.0 <= rep["max_quantity_gap"] <= 2e-6, case
        worst = max(worst, rep["max_equity_rel_diff"])
        reasons |= {r for r, k in rep["exit_reasons"].items() if k}
    assert reasons == {"signal", "stop_loss", "take_profit", "trailing_stop"}


@pytest.mark.parametrize("execution", ["next_open", "close"])
def test_parity_with_same_bar_trades_and_lens(execution):
    # Tight stop and target on volatile data: many exits in the entry bar and ambiguous bars.
    data = _mock("vol")
    lens, _ = _synthetic_lens(data)
    for kw in ({}, {"lens": lens}):
        for pct in (100, 30):
            strat = MovingAverageCrossover(StrategyParams(short_window=5, long_window=20, fee_bps=50,
                                                          slippage_bps=20, execution=execution,
                                                          stop_loss_pct=1, take_profit_pct=1))
            rep = parity_report(strat, data, position_size_pct=pct, bars_per_year=252, strict=False, **kw)
            assert rep["same_trades"] and rep["same_reasons"] and rep["same_pending"], (kw.keys(), pct)
            assert rep["max_price_diff"] == 0.0
            assert rep["max_equity_rel_diff"] <= 1e-9, rep["max_equity_rel_diff"]
            if execution == "next_open":
                assert rep["same_bar_trades"] >= 3
            if kw:
                assert rep["lens"]["vectorized"] == rep["lens"]["events"]
                assert rep["lens"]["events"]["resolved"] >= 3


# ----------------------------------------------------- Strict, prefixes, RSI/MACD
@pytest.mark.parametrize("execution", ["next_open", "close"])
def test_strict_matches_fast_and_prefixes_with_stops(execution):
    data = _mock("spy")
    strat = MovingAverageCrossover(StrategyParams(short_window=5, long_window=20, fee_bps=5, execution=execution,
                                                  stop_loss_pct=1.5, take_profit_pct=3, trailing_pct=1))
    fast = run_event_backtest(strat, data, strict=False)
    strict = run_event_backtest(strat, data.iloc[:200], strict=True)
    pd.testing.assert_series_equal(strict.equity_curve, fast.equity_curve.iloc[: len(strict.equity_curve)],
                                   check_exact=True)
    for k in (21, 22, 60, 300, len(data) - 1):
        part = run_event_backtest(strat, data.iloc[:k], strict=False)
        pd.testing.assert_series_equal(part.equity_curve, fast.equity_curve.iloc[: len(part.equity_curve)],
                                       check_exact=True)
        # With `close` the order at the close of the prefix's last bar is pending, not executed.
        last = data.index[k - 1]
        cut = fast.trades[(fast.trades.index < last) if execution == "close" else (fast.trades.index <= last)]
        mine = part.trades[part.trades.index < last] if execution == "close" else part.trades
        assert mine["reason"].tolist() == cut["reason"].tolist()


def test_every_strategy_parity_with_stops():
    from tests.test_event_driven import STRATEGIES

    data = _mock("spy")
    for name, make in STRATEGIES.items():
        rep = parity_report(make(fee_bps=5, slippage_bps=5, stop_loss_pct=2, trailing_pct=3), data, strict=False)
        assert rep["same_trades"] and rep["same_reasons"] and rep["max_price_diff"] == 0.0, name
        assert rep["max_equity_rel_diff"] <= 1e-9, name


def test_stops_need_high_and_low():
    data = _frame(BASE).drop(columns=["high"])
    with pytest.raises(ValueError, match="high"):
        run_event_backtest(_fixed(stop_loss_pct=5), data, bars_per_year=252, strict=False)


# ------------------------------------------- Stop of the bot's protections
class _RiskStop(NoRisk):
    """At bar `at`, in position, asks for the exit with the reason of the bot's protections stop."""

    def __init__(self, at: str) -> None:
        self.at = at

    def review(self, target, context):
        if context.bar == self.at and context.entry_price is not None:
            return RiskDecision(target=Target("ASSET", 0.0, reason="risk_stop_loss"))
        return RiskDecision(target=target)


@pytest.mark.parametrize("execution, sell_bar", [("next_open", 3), ("close", 2)])
def test_risk_stop_loss_reason_is_recorded(execution, sell_bar):
    data = _frame(BASE)
    ev = run_event_backtest(_fixed(execution=execution), data, risk=_RiskStop(data.index[2].isoformat()),
                            bars_per_year=252, strict=False)
    sells = ev.trades[ev.trades["side"] == "SELL"]
    assert sells["reason"].iloc[0] == "risk_stop_loss" and sells.index[0] == data.index[sell_bar]
    assert ev.round_trips["exit_reason"].iloc[0] == "risk_stop_loss"
    assert ev.metrics["exit_reasons"]["risk_stop_loss"] == 1
    # Without the strategy's stop and without the risk stop the key is not there, as before.
    assert "exit_reasons" not in run_event_backtest(_fixed(execution=execution), data, bars_per_year=252,
                                                    strict=False).metrics


def test_risk_stop_loss_with_strategy_stops():
    data = _frame(_with(4, (100.5, 101.0, 90.0, 100.0)))
    ev = run_event_backtest(_fixed(stop_loss_pct=50), data, risk=_RiskStop(data.index[2].isoformat()),
                            bars_per_year=252, strict=False)
    # The strategy's stop (50%) does not trigger: the first exit is the risk one, counted separately; then
    # (this fake risk has no pauses) it re-enters on bar 4 and exits on signal at 5.
    assert ev.metrics["exit_reasons"] == {"signal": 1, "stop_loss": 0, "take_profit": 0, "trailing_stop": 0,
                                          "risk_stop_loss": 1}


def test_round_trip_table_accepts_risk_stop_loss():
    from strategy.metrics import round_trip_table
    from strategy.quant_model import EVENT_EXIT_REASONS, EXIT_REASONS

    assert "risk_stop_loss" in EVENT_EXIT_REASONS and "risk_stop_loss" not in EXIT_REASONS
    idx = pd.date_range("2024-01-01", periods=3, freq="D")
    trades = pd.DataFrame({"side": ["BUY", "SELL"], "price": [100.0, 95.0], "reason": ["signal", "risk_stop_loss"]},
                          index=idx[:2])
    rt = round_trip_table(trades, idx, 0.0)
    assert rt["exit_reason"].tolist() == ["risk_stop_loss"]


# ------------------------------------------ Order of the checks in decide and notes
STOP_ROWS = [(100, 101, 99, 100, 0), (100, 101, 99, 100, 1), (100, 101, 99, 100, 1), (100, 101, 90, 95, 1),
             (95, 96, 94, 95, 1), (95, 96, 94, 95, 1), (95, 96, 94, 95, 1), (95, 96, 94, 95, 1)]


class _From(NoRisk):
    """From bar `start` on: blocks (`blocked`) or removes the target with a note (`note`)."""

    def __init__(self, mode: str, start: str) -> None:
        self.mode, self.start = mode, start

    def review(self, target, context):
        if context.bar >= self.start:
            if self.mode == "blocked":
                return RiskDecision(target=None, blocked="stale data")
            return RiskDecision(target=None, note="intended pause")
        return RiskDecision(target=target)


@pytest.mark.parametrize("mode", ["blocked", "note"])
def test_after_a_stop_no_buy_is_due_so_nothing_is_skipped(mode):
    # Stop at bar 3 with the signal still at 1: the BUY is not due (no re-entry), so neither a
    # block nor a risk note must record skipped BUYs.
    data = _frame([tuple(float(v) for v in r[:4]) + (r[4],) for r in STOP_ROWS])
    ev = run_event_backtest(_fixed(stop_loss_pct=5), data, risk=_From(mode, data.index[4].isoformat()),
                            bars_per_year=252, strict=False)
    assert ev.trades["reason"].tolist() == ["signal", "stop_loss"]
    assert ev.skipped.empty and ev.metrics["skipped_buys"] == 0
    if mode == "note":                                # the note stays recorded per bar
        assert list(ev.risk_notes.index) == list(data.index[4:])
        assert set(ev.risk_notes["note"]) == {"intended pause"}


def test_note_with_a_due_sell_is_not_a_skipped_buy():
    # In position with signal at 0 (SELL due) with target None and a note: no SELL, no entry in
    # skipped (notes concern BUYs), the note stays in risk_notes.
    data = _frame(BASE)
    ev = run_event_backtest(_fixed(), data, risk=_From("note", data.index[4].isoformat()), bars_per_year=252,
                            strict=False)
    assert ev.trades["side"].tolist() == ["BUY"]
    assert ev.skipped.empty
    assert list(ev.risk_notes.index) == list(data.index[4:]) and ev.metrics["pending_order"] is None


def test_risk_notes_empty_without_notes():
    ev = run_event_backtest(_fixed(), _frame(BASE), bars_per_year=252, strict=False)
    assert ev.risk_notes.empty and list(ev.risk_notes.columns) == ["note"]
