"""
backtest/event_driven.py
========================
Event-driven backtest with the same `PaperBroker` as the bot,
fixed quantity (`TRADE_QUANTITY`) and fixed risk per trade with the ATR
of the signal candle (`volatility=`, `SIZER=volatility`).

Like Zipline Reloaded and Backtrader, the bars are processed in order: the
strategy sees only the data up to the current bar and every order goes through the
simulated broker, with its cash, its commission on the notional and its
slippage. The steps are those of `TradingEngine.run_cycle`
(`core/pipeline.py`): signal -> `Target` -> `RiskManager` -> `Sizer` ->
`Executor`. It serves to verify the vectorized backtest
(`BaseStrategy.backtest`): `parity_report` compares the two.

It also runs on the serverless site, with `engine=events`: the broker no longer
imports `config` at startup (the file list is `PY_FILES` of
`tools/build_static_site.py`).

Execution rule, like the vectorized one:

* `next_open` (default): the decision taken at the close of bar t−1 is
  executed on bar t at the reference price (open of t, or close of t−1 if
  the open is missing), with the date of t. The quantity is computed at that moment, at the
  execution price: it is a notional order («invest p% of the
  cash»); the signal still uses only data up to t−1. Then the account is
  valued at the close of t.
* `close` (for comparison only): the equity of t is recorded before executing,
  then the order is executed at the close of t with the date of t (the vectorized one dates
  the trade on the signal bar and puts the return on the following bar).

Which bot it represents: with `execution="close"`, daily data and `strict`
the backtest coincides order by order with `run_cycle` called once per
bar (verified by `tests/test_event_driven.py`). The intraday bot instead
computes the signal on closed candles only and executes at the last price, with
one decision per cycle and not per bar (on GitHub Actions one cycle every hour,
that is every 12 bars at 5 minutes): that rhythm is not modelled here.

The backtest starts from bar t0 = the latest among the warm-up
(`warmup_bars()`), `start` and the last bar of the shortest series that the
strategy accepts (`signal_min_bars` − 1): before that the strategy rejects the
data (`InsufficientDataError`), as it would with the bot. For the strategies in
`strategy/` `signal_min_bars` = `warmup_bars()` + 1 (contract verified by
`tests/test_strategy_contract.py`), so t0 is the vectorized one's. A signal that
changes on the last bar is not executed: it is `pending_order`.

Stop loss, take profit, trailing stop and channel trailing with the same per-bar rule
as the vectorized one (`_bar_exit` of `strategy/quant_model.py`): with `next_open` at
every bar the decision of t−1 is executed at the open, then, if in position, the
bar is checked (on the entry bar no gap and the stop at min(level,
open)), then the equity at the close, then the decision of t; with `close` the check
starts from the bar after the order, gap included. The exit is a SELL at level X
sent to the broker (executed at X·(1 − s), with commission, reason `stop_loss`,
`take_profit` or `trailing_stop`), which does not go through the risk check (it is
like a stop order already at the broker). After a protective exit no re-entry
until the signal goes back to 0. Levels from the BUY's executed price, trailing peak from the highs of
the previous bars. Channel (`trailing_channel_bars` = N, reason
`trailing_channel`): level_a = floor_a, level_t = max(level_{t−1}, floor_t), with floor_t = minimum
of the N previous bars computed on the whole series (not from the stretch starting at t0), as in the vectorized one. With `lens` the ambiguous bars are
decided with the sub-candles, as in the vectorized one. The bot applies the strategy's
stops (`STOP_LOSS_PCT`, `TAKE_PROFIT_PCT`, `TRAILING_PCT`) with the
rule of the `close` path (`core.pipeline.StrategyExits`, without a lens: ambiguous
bars go to the stop): with one cycle per candle bot and backtest coincide
order by order (`tests/test_bot_exits.py`). The bot's protections stop
(`RISK_STOP_LOSS_PCT`) is per cycle, at the market price: here it is a `RiskManager`
that asks for the sale, and the SELL carries the target's reason (`risk_stop_loss`).
"""

from __future__ import annotations

import copy
import math
import numbers
from dataclasses import asdict, dataclass, field, replace
from typing import Any

import numpy as np
import pandas as pd

from core.pipeline import (
    DataGuard,
    Executor,
    FixedQuantitySizer,
    MarketView,
    NoRisk,
    OrderIntent,
    PercentOfCashSizer,
    RiskContext,
    RiskManager,
    Sizing,
    Target,
    VolatilitySizer,
    account_view,
    exit_intent,
    find_protection,
    stop_distance,
    target_from_signal,
)
from execution.broker import STATUS_FILLED, STATUS_REJECTED, PaperBroker
from strategy.metrics import round_trip_table, time_formatter
from strategy.quant_model import (
    EVENT_EXIT_REASONS,
    EXIT_REASONS,
    RATING_DAILY_MISSING,
    RISK_DAILY_REASONS,
    RISK_STOP_REASON,
    BaseStrategy,
    _bar_exit,
    _lens_reader,
    _reference_price,
    check_close,
    check_execution,
    check_lens,
    channel_floor,
    check_position_size,
    check_rating_filter,
    compute_metrics,
    exit_bars,
    exit_levels,
    exit_reason_keys,
    lens_duration,
    position_returns,
    start_position,
)

ENGINE = "events"
# Volatility-based quantity (`volatility=` of `run_event_backtest`).
VOLATILITY_FIXED_TEXT = "trade_quantity > 0 and volatility sizing are mutually exclusive"
VOLATILITY_PARITY_TEXT = ("sizer=volatility: the vectorized engine does not model quantity based on volatility, "
                                                    "no comparison.")
TRADE_COLUMNS = ["side", "price", "quantity", "fee", "reason", "order_id"]
REJECTED_COLUMNS = ["side", "price", "quantity", "reason", "order_id"]
SKIPPED_COLUMNS = ["side", "price", "quantity", "reason"]


@dataclass
class EventBacktestResult:
    """
    Result of `run_event_backtest`.

    `equity_curve` = cash + position × close of every bar from t0 (from the broker's
    exact fields, not from `get_account()`, which rounds to 2 decimals).
    `trades`: executed orders (side, executed price, quantity, commission,
    reason, id), dated with the execution bar as in the broker.
    `rejected`: orders rejected by the broker. `skipped`: orders due but not
    sent, **one entry per bar** in which the order was due (BUY already
    rejected with the same cash, zero quantity, order stopped by the risk
    check, SELL too): a BUY not repeated for 4 bars is 4 entries
    (`metrics["skipped_buys"]`, `metrics["skipped_sells"]`). `positions`: 1 if
    in position when the bar's equity is recorded. `broker_state`:
    `PaperBroker.to_state()` at the end.

    `round_trips`: complete trades from the real orders; the sum of the `pnl` is
    final equity − capital. `net_pct` = pnl / (entry notional +
    commission), that is (P_out/P_in)·(1 − c)/(1 + c) − 1: the vectorized one uses
    (P_out/P_in)·(1 − c)² − 1, so (1 + net_pct) here is the vectorized one's
    divided by (1 − c²). The statistics in `metrics` (win rate,
    expectancy…) use the vectorized convention, to compare them.
    """

    metrics: dict
    equity_curve: pd.Series = field(repr=False)
    trades: pd.DataFrame = field(repr=False)
    rejected: pd.DataFrame = field(repr=False)
    skipped: pd.DataFrame = field(repr=False)
    benchmark_curve: pd.Series = field(repr=False)
    round_trips: pd.DataFrame = field(repr=False)
    positions: pd.Series = field(repr=False)
    broker_state: dict = field(repr=False)
    # Risk check notes (`RiskDecision.note`), one row per bar with the note, even when they did not
    # stop a due order (index = decision bar, `note` column).
    risk_notes: pd.DataFrame = field(default_factory=lambda: pd.DataFrame(columns=["note"]), repr=False)
    # Indicator warm-up (`BaseStrategy.warmup_report`), the same as the vectorized one's
    # on the same data: it goes in the JSON as `to_dict()["warmup"]`.
    warmup: dict | None = field(default=None, repr=False)


def _check_quantity(value: Any) -> float:
    """
    `trade_quantity` as the bot reads it (`sizer_from_settings`): > 0 is the
    fixed quantity, <= 0 means «use the share of the cash» (returns 0).
    Accepts NumPy numbers; `ValueError` for booleans, text, NaN and infinity
    (`Settings` rejects them at startup).
    """
    ok = isinstance(value, numbers.Real) and not isinstance(value, (bool, np.bool_))
    if ok:
        try:
            ok = math.isfinite(value)
        except OverflowError:
            ok = False
    if not ok:
        raise ValueError(f"trade_quantity must be a finite number (<= 0 = share of cash), received {value!r}.")
    return float(value) if value > 0 else 0.0


def _check_pct(value: Any) -> float:
    """
    Share of the cash as in the vectorized one and in `/api/backtest`: 0 < share <= 100.
    The bot would limit 150 to 100 and with 0 would not buy: here they are clear errors
    (the share the bot really uses is obtained with `resolve_position_size`).
    """
    if isinstance(value, (bool, np.bool_)) or not isinstance(value, numbers.Real):
        raise ValueError(f"position_size_pct must be a number, received {value!r}.")
    return check_position_size(float(value))


def _frame(rows: list[tuple], columns: list[str], index: pd.Index, bars: list[int]) -> pd.DataFrame:
    """Rows dated with the bars `bars` of `index` (same index type as the data, even if empty)."""
    frame = pd.DataFrame(rows, columns=columns, index=index[np.asarray(bars, dtype=int)])
    for col in ("price", "quantity", "fee"):
        if col in frame.columns:
            frame[col] = frame[col].astype(float)
    # Text with the same type even for an empty frame (with pandas 3 it would be object instead of str).
    for col in ("side", "reason", "order_id", "note"):
        if col in frame.columns:
            frame[col] = frame[col].astype(str)
    return frame


def _accepts(strategy: BaseStrategy, data: pd.DataFrame, n: int) -> bool:
    try:
        strategy.generate_signals(data.iloc[:n].copy())
    except ValueError:
        return False
    return True


def signal_min_bars(strategy: BaseStrategy, data: pd.DataFrame, guess: int | None = None) -> int:
    """
    Minimum bars that `generate_signals` accepts (the shortest initial series of
    `data`), searching **only upward** from `guess` (normally
    `warmup_bars() + 1`, which the strategies' contract guarantees:
    `tests/test_strategy_contract.py`). If `guess` is accepted `guess` is returned
    with a single attempt; otherwise exponential jumps (guess + 1, + 2,
    + 4…) up to an accepted series and binary search between the last rejected
    one and that one. It presupposes monotonicity, like `strategy.lookahead.min_bars`: if
    n bars are enough, n + 1 are enough too (verified for every strategy in
    `strategy/` by the contract test); a strategy that accepted series shorter
    than `guess` would not show it. The whole series must be
    accepted (the caller has already tried it).
    """
    n = len(data)
    lo = min(max(int(guess or 1), 1), n)
    if _accepts(strategy, data, lo):
        return lo
    step = 1
    hi = min(lo + step, n)
    while not _accepts(strategy, data, hi):     # rejects it; hi = lo + 1, + 2, + 4…
        if hi >= n:
            raise ValueError(f"The strategy also rejects the whole series ({n} bars).")
        lo = hi
        step *= 2
        hi = min(lo + step, n)
    while hi - lo > 1:                          # lo rejects it, hi accepts it
        mid = (lo + hi) // 2
        if _accepts(strategy, data, mid):
            hi = mid
        else:
            lo = mid
    return hi


def run_event_backtest(
    strategy: BaseStrategy,
    data: pd.DataFrame,
    *,
    symbol: str = "ASSET",
    position_size_pct: float | None = None,
    trade_quantity: float = 0.0,
    risk: RiskManager | None = None,
    bars_per_year: int | None = None,
    start: str | pd.Timestamp | None = None,
    strict: bool = True,
    lens: pd.DataFrame | None = None,
    lens_interval=None,
    volatility: dict | None = None,
    rating_daily: pd.DataFrame | None = None,
) -> EventBacktestResult:
    """
    Event-driven backtest of `strategy` on `data` with a new `PaperBroker`
    (capital, commission and slippage from the strategy's parameters).

    Sizing as `sizer_from_settings`: fixed quantity if
    `trade_quantity` > 0 (<= 0 = share), otherwise `position_size_pct`
    (None = the strategy's; 0 < share <= 100, like the vectorized one)
    of the cash at every BUY. `risk` (default `NoRisk`) receives the target with
    `RiskContext`: close price, view of the account, `bar` (ISO of the bar),
    `equity` (cash + position × close, exact from the broker) and `entry_price`
    (executed price of the last BUY if in position, otherwise None), without
    `data_info`: `DataGuard`, which checks the provenance and age of the data, here
    is a `ValueError`. `blocked` stops the due order (entry in `skipped`); a
    `target` None with `note` when a BUY was due is an intended protection:
    entry in `skipped` with the note as reason, without a block.

    `strict=True`: at every bar the strategy receives only `data.iloc[:t+1]`
    (`latest_signal`), so no future data, at the cost of O(n²) (about
    1.5 s for 1440 bars and 10 s for 6000 with the SMA). `strict=False`:
    `generate_signals` just once and the signal of t read from there: fast, and
    equal to `strict` for strategies without look-ahead
    (`strategy/lookahead.py` verifies it). In both a signal that is not an
    integer (NaN) is a `ValueError`, as for the bot; a signal other than 0 and 1
    gives no orders, as in `run_cycle`.

    The evaluation starts from t0 (see the module docstring); `ValueError`
    with `next_open` without the `open` column, active stops without `high` and
    `low`, invalid sizing parameters, invalid `lens` or
    no bar to evaluate. With active stops, or with at least one `risk_stop_loss`
    exit, the metrics have `exit_reasons` over the reasons of
    `EVENT_EXIT_REASONS` (the vectorized ones plus `risk_stop_loss`; `trailing_channel` only with the channel
    on); with
    `lens` also `lens` (`{"used", "ambiguous_bars", "resolved",
    "unresolved"}`), like the vectorized one, and `lens_interval` is the duration of the
    bars for the window of the last one (see `lens_duration`). A SELL carries the
    target's reason (`Target.reason`, "signal" if empty). `risk_notes`: the
    risk notes per bar.

    Decision rule, the same as `run_cycle`: BUY if the target's weight is
    > 0 and there is no position; SELL the whole position if the weight is
    0; a rejected BUY is not repeated with the same cash (`Executor`).

    `rating_daily` (with `rating_filter` on in the strategy's parameters): daily candles of the
    technical consensus (the same bars if the backtest is daily). Off it is not read; on without it, `ValueError`.
    In `decide(t)`, **last** (after stops, blocks and risk notes, like `TradingEngine`): a due BUY
    passes only if the label in force on the execution bar t + 1 (`strategy.rating.labels_at`) is allowed by the
    mode; denied it is a skipped BUY (`skipped`, with `RATING_SKIP_TEXT`), retried at every bar. On the last bar
    it is not filtered (it is `pending_order`). The metrics have `rating_skipped_buys` only when on.

    `volatility` (the bot's `SIZER=volatility`): dictionary with `risk_pct`, `atr_mult` and
    `atr_window` for the fixed risk per trade (`VolatilitySizer`, cap = `position_size_pct`). Wilder's
    ATR is computed once on the whole series from bar 0 and read at the **signal bar**: t − 1
    with `next_open` (never the execution bar), t with `close`. Wilder is causal: same value on the same
    series; with windows starting from different bars (the period downloaded by the bot and the backtest's) the
    difference shrinks by a factor (w−1)/w at every bar, with w = `atr_window`. Without ATR on that bar
    the BUY is skipped with the reason. With `trade_quantity` > 0 it is a `ValueError`; `high`, `low` and `close` are needed. Metrics:
    `sizing` = "volatility", `position_size_pct` = the cap, `volatility_sizing` = the three parameters.
    """
    p = strategy.params
    execution = check_execution(getattr(p, "execution", "next_open"))
    levels = exit_levels(p)
    if levels and not {"high", "low"} <= set(data.columns):
        raise ValueError("Stop loss, take profit, trailing stop and channel trailing require the columns "
                                                  "'high' and 'low'.")
    if lens is not None:
        check_lens(lens)
        duration = lens_duration(lens_interval)
    if "close" not in data.columns:
        raise ValueError("The DataFrame must contain the 'close' column.")
    if execution == "next_open" and "open" not in data.columns:
        raise ValueError("With execution='next_open' the 'open' column is required; without open use execution='close'.")
    if isinstance(risk, DataGuard):
        raise ValueError("DataGuard checks the origin and age of the data (DataInfo), which a backtest does not have: "
                                                  "use NoRisk or a RiskManager that does not read context.data_info.")
    rating_mode = check_rating_filter(getattr(p, "rating_filter", "off"))
    rating_labels = rating_ok = None
    if rating_mode != "off":
        if rating_daily is None:
            raise ValueError(RATING_DAILY_MISSING)
        from strategy.rating import (   # only when on
            INSUFFICIENT_TEXT,
            LABELS,
            RATING_FILTER_ALLOWED,
            RATING_SKIP_TEXT,
            daily_rating_labels,
            labels_at,
        )

        rating_labels = labels_at(data.index, daily_rating_labels(rating_daily)).to_numpy(dtype=object)
        rating_ok = np.array([x in RATING_FILTER_ALLOWED[rating_mode] for x in rating_labels], dtype=bool)
    rating_skips = [0]
    fixed = _check_quantity(trade_quantity)
    pct = _check_pct(p.position_size_pct if position_size_pct is None else position_size_pct)
    if volatility is not None and fixed > 0:
        raise ValueError(VOLATILITY_FIXED_TEXT)

    n = len(data)
    warmup = int(strategy.warmup_bars())
    # The whole series first of all: a strategy error (missing columns…) comes out as it is.
    full_frame = strategy.generate_signals(data)
    full_signals = full_frame["signal"].to_numpy()
    warmup_info = strategy.warmup_report(data, full_frame)
    min_bars = signal_min_bars(strategy, data, guess=warmup + 1)
    t0 = max(warmup, start_position(data.index, start), min_bars - 1)
    if t0 >= n:
        raise ValueError(f"No bar to evaluate: {n} bars, warm-up {warmup}, requested start {start!r}.")

    index = data.index
    close = data["close"].to_numpy(dtype=float)
    check_close(close[t0:], index[t0:])
    open_all = data["open"].to_numpy(dtype=float) if "open" in data.columns else None
    # Same reference price as the vectorized one, computed on the same stretch (from t0).
    ref, missing = (_reference_price(close[t0:], open_all[t0:], execution) if execution == "next_open"
                    else (None, np.zeros(n - t0, dtype=bool)))

    # Protective exits: same opens, highs and lows as the vectorized one (from the stretch starting at t0).
    sl, tp, tr = (levels.get(k) for k in ("stop_loss_pct", "take_profit_pct", "trailing_pct"))
    sl, tp, tr = (None if v is None else v / 100 for v in (sl, tp, tr))
    lens_stats = {"ambiguous_bars": 0, "resolved": 0, "unresolved": 0}
    lens_bar = None
    if levels:
        bar_open, bar_high, bar_low = exit_bars(close[t0:], open_all[t0:] if open_all is not None else None,
                                                data["high"].to_numpy(dtype=float)[t0:],
                                                data["low"].to_numpy(dtype=float)[t0:])
        if lens is not None:
            lens_bar = _lens_reader(index[t0:], lens, bar_high, bar_low, duration)
    # Channel trailing: minimum of the last N bars on the whole series, from bar 0 (like the
    # vectorized one and the bot); read at bar t with `ch_floor[t - t0]`.
    ch = levels.get("trailing_channel_bars")
    ch_floor = None
    if ch is not None:
        _, _, low_full = exit_bars(close, open_all, data["high"].to_numpy(dtype=float),
                                   data["low"].to_numpy(dtype=float))
        ch_floor = channel_floor(low_full, ch)[t0:]

    def signal_at(t: int) -> int:
        # Like `latest_signal` (which does int(...)): NaN or non-numeric values are an error in both modes.
        try:
            if strict:
                return strategy.latest_signal(data.iloc[: t + 1])["signal"]
            return int(full_signals[t])
        except (ValueError, TypeError) as exc:
            raise ValueError(f"Invalid signal at bar {index[t]}: {exc}") from exc

    fee_bps, slippage_bps = float(p.fee_bps), float(getattr(p, "slippage_bps", 0.0))
    broker = PaperBroker(initial_cash=p.initial_capital, fee_bps=fee_bps, slippage_bps=slippage_bps)
    atr_all = None
    if volatility is not None:
        sizer = VolatilitySizer(**volatility, cap_pct=pct)
        # Once on the whole series, from bar 0. Same value as the bot on the same series; with windows
        # starting from different bars the difference shrinks by a factor (w−1)/w at every bar (w = atr_window).
        atr_all = sizer.atr_series(data).to_numpy(dtype=float)
    elif fixed > 0:
        sizer = FixedQuantitySizer(fixed)
    else:
        sizer = PercentOfCashSizer(pct)
    executor = Executor(broker)
    risk = risk or NoRisk()
    protection = find_protection(risk)
    if protection is not None:
        # The day's budget is computed only with at least one stop (same rule as the bot).
        protection.stop_known = sl is not None or protection.stop_loss_pct > 0 or volatility is not None

    trades: list[tuple] = []
    trade_bars: list[int] = []
    rejected: list[tuple] = []
    rejected_bars: list[int] = []
    skipped: list[tuple] = []
    skipped_bars: list[int] = []
    notes: list[tuple] = []
    note_bars: list[int] = []

    def would_trade(target: Target | None) -> str | None:
        position = broker.get_position(symbol)
        if target is None:
            return None
        if target.weight > 0 and position <= 0:
            return "BUY"
        if target.weight == 0 and position > 0:
            return "SELL"
        return None

    def skip(t: int, side: str | None, price: float, quantity: float, reason: str) -> None:
        skipped.append((side, float(price), float(quantity), reason))
        skipped_bars.append(t)

    # Open trade for the protective exits: executed entry price, levels, trailing peak and entry
    # bar; `stopped` = exited through a stop with the signal still at 1 (no re-entry until it goes back to 0).
    # `entry_price`: executed price of the last BUY (for `RiskContext`, even without stops).
    state: dict[str, Any] = {"trade": None, "stopped": False, "entry_price": None}

    def decide(t: int) -> Target | None:
        """Target from the signal of t, after the risk check (None if stopped or without a signal)."""
        value = signal_at(t)
        if value == 0:
            state["stopped"] = False
        target = target_from_signal(symbol, value) if value in (0, 1) else None
        account = account_view(broker, symbol, fee_bps=fee_bps, slippage_bps=slippage_bps)
        position = broker.positions.get(symbol, 0.0)
        context = RiskContext(price=float(close[t]), account=account, bar=index[t].isoformat(),
                              equity=broker.cash + position * float(close[t]),
                              entry_price=state["entry_price"] if position > 0 else None)
        decision = risk.review(target, context)
        if decision.note:
            notes.append((decision.note,))
            note_bars.append(t)
        # The stop first of all: after a protective exit with the signal at 1 the BUY is not due, so neither
        # a block nor a note «skips» it.
        if state["stopped"] and target is not None and target.weight > 0:
            return None                                # after a stop: no re-entry with the signal at 1
        if decision.blocked:
            side = would_trade(decision.target if decision.target is not None else target)
            if side is not None:
                quantity = broker.get_position(symbol) if side == "SELL" else 0.0
                skip(t, side, close[t], quantity, decision.blocked)
            return None
        if decision.target is None and decision.note and would_trade(target) == "BUY":
            skip(t, "BUY", close[t], 0.0, decision.note)    # intended protection: BUY not sent, not a block
            return None
        # Consensus filter, last as in the bot: it looks at the execution bar t + 1; the last bar
        # (pending order) is not filtered.
        if (rating_ok is not None and t < n - 1 and not rating_ok[t + 1]
                and would_trade(decision.target) == "BUY"):
            rating_skips[0] += 1
            label = rating_labels[t + 1]
            skip(t, "BUY", close[t], 0.0, RATING_SKIP_TEXT.format(
                label_text=LABELS[label] if label else INSUFFICIENT_TEXT, mode=rating_mode))
            return None
        return decision.target

    def record(order, t: int, reason: str = "signal") -> None:
        if order.status == STATUS_FILLED:
            fee = order.quantity * order.price * order.fee_bps / 10_000
            trades.append((order.side, order.price, order.quantity, fee, reason, order.id))
            trade_bars.append(t)
            state["entry_price"] = float(order.price) if order.side == "BUY" else None
            if order.side == "BUY" and levels:
                p_in = float(order.price)
                state["trade"] = {"bar": t, "peak": p_in, "channel": None,
                                  "stop": p_in * (1 - sl) if sl is not None else None,
                                  "target": p_in * (1 + tp) if tp is not None else None}
            elif order.side == "SELL":
                state["trade"] = None
        elif order.status == STATUS_REJECTED:
            rejected.append((order.side, order.price, order.quantity, order.reason, order.id))
            rejected_bars.append(t)

    def protect(t: int, entry_next_open: bool) -> None:
        """Protective exit on bar t (`_bar_exit`, like the vectorized one): SELL at level X by the broker."""
        trade = state["trade"]
        i = t - t0
        trail = trade["peak"] * (1 - tr) if tr is not None else None
        if ch_floor is not None and np.isfinite(ch_floor[i]):     # the level rises and never falls, from floor_a
            trade["channel"] = ch_floor[i] if trade["channel"] is None else max(trade["channel"], ch_floor[i])
        hit, lens_state = _bar_exit(bar_open[i], bar_high[i], bar_low[i], trade["stop"], trail, trade["target"],
                                    gap=not entry_next_open, cap=entry_next_open,
                                    lens_bar=lens_bar(i) if lens_bar is not None else None,
                                    peak=trade["peak"] if tr is not None else None, channel=trade["channel"])
        if lens_state is not None:
            lens_stats["ambiguous_bars"] += 1
            lens_stats[lens_state] += 1
        if hit is None:
            trade["peak"] = max(trade["peak"], bar_high[i])
            return
        price, why = hit
        intent = OrderIntent(symbol, "SELL", broker.get_position(symbol), float(price), why)
        record(executor.execute(intent, timestamp=index[t].isoformat()), t, why)
        state["stopped"] = True

    def act(target: Target | None, t: int, price: float) -> None:
        """Same rule as `run_cycle`, with the order dated to bar `t`."""
        side = would_trade(target)
        stamp = index[t].isoformat()
        if side == "BUY":
            account = account_view(broker, symbol, read_position=False, fee_bps=fee_bps, slippage_bps=slippage_bps,
                                   read_cash=getattr(sizer, "needs_cash", True))
            if atr_all is not None:
                # Signal candle: the one before the execution with next_open, the same with close.
                sig = t - 1 if execution == "next_open" else t
                value = float(atr_all[sig])
                sizing = sizer.size(target, price, account,
                                    MarketView(value if math.isfinite(value) else None, index[sig].isoformat()))
            else:
                sizing = sizer.size(target, price, account)
            if sizing.intent is not None and protection is not None and protection.daily_loss_pct > 0:
                # Day's loss budget: same computation as the bot (`TradingEngine._daily_budget`).
                fill = price * (1 + slippage_bps / 10_000)
                distance = stop_distance(
                    fill, strategy_stop_pct=levels.get("stop_loss_pct"), risk_stop_pct=protection.stop_loss_pct,
                    atr=float(atr_all[sig]) if atr_all is not None else None,
                    atr_mult=sizer.atr_mult if atr_all is not None else None)
                intent, note, _ = protection.daily_budget(sizing.intent, fill, distance)
                if note:
                    notes.append((note,))
                    note_bars.append(t)
                sizing = Sizing(None, note) if intent is None else Sizing(intent, sizing.skipped)
            if sizing.intent is None:
                skip(t, "BUY", price, 0.0, sizing.skipped or f"BUY skipped: zero quantity for {symbol}")
                return
            key = executor.rejection_key(sizing.intent)
            why = executor.repeated(sizing.intent, key)
            if why is not None:
                skip(t, "BUY", price, sizing.intent.quantity, why)
                return
            record(executor.execute(sizing.intent, key=key, timestamp=stamp), t)
        elif side == "SELL":
            # Target's reason (for example `risk_stop_loss` of the bot's protections), otherwise "signal".
            record(executor.execute(exit_intent(target, broker.get_position(symbol), price), timestamp=stamp), t,
                   target.reason or "signal")

    def mark(t: int) -> float:
        broker.mark_price(symbol, float(close[t]))
        return broker.cash + broker.positions.get(symbol, 0.0) * float(close[t])

    equity = np.empty(n - t0)
    held = np.zeros(n - t0)
    pending: str | None = None
    target: Target | None = None
    for t in range(t0, n):
        i = t - t0
        if execution == "next_open":
            if t > t0:
                act(target, t, float(ref[i]))          # decision of t−1, at the reference price of t
            if state["trade"] is not None:             # in position: stop, target and trailing on bar t
                protect(t, entry_next_open=state["trade"]["bar"] == t)
            equity[i] = mark(t)
            held[i] = float(broker.get_position(symbol) > 0)
            target = decide(t)
            if t == n - 1:
                pending = would_trade(target)
        else:
            if state["trade"] is not None and state["trade"]["bar"] < t:
                protect(t, entry_next_open=False)       # from the bar after the order, gap included
            equity[i] = mark(t)                         # before the order at the close of t
            held[i] = float(broker.get_position(symbol) > 0)
            target = decide(t)
            if t < n - 1:
                act(target, t, float(close[t]))
            else:
                pending = would_trade(target)

    eval_index = index[t0:]
    equity_curve = pd.Series(equity, index=eval_index, name="equity")
    positions = pd.Series(held, index=eval_index, name="positions")
    previous = np.concatenate(([float(p.initial_capital)], equity[:-1]))
    strategy_returns = pd.Series(equity / previous - 1, index=eval_index)

    # Buy & Hold as in the vectorized one: buys on bar t0+1 with the same rule and the same costs.
    close_s = data["close"].iloc[t0:].astype(float)
    open_s = data["open"].iloc[t0:].astype(float) if "open" in data.columns else None
    bench_held = pd.Series(1.0, index=close_s.index)
    bench_held.iloc[0] = 0.0
    bench_ret, _, _ = position_returns(close_s, open_s, bench_held, fee_bps, execution, slippage_bps)
    benchmark = p.initial_capital * (1 + bench_ret).cumprod()
    benchmark.name = "benchmark"

    trades_df = _frame(trades, TRADE_COLUMNS, index, trade_bars)
    metrics = compute_metrics(
        strategy_returns=strategy_returns,
        asset_returns=bench_ret,
        equity=equity_curve,
        trades=trades_df[["side", "price", "reason"]],
        initial_capital=p.initial_capital,
        risk_free_rate=getattr(p, "risk_free_rate", 0.0),
        bars_per_year=bars_per_year,
        fee_bps=fee_bps,
        positions=positions,
    )
    high_s = data["high"].iloc[t0:] if "high" in data.columns else None
    low_s = data["low"].iloc[t0:] if "low" in data.columns else None
    round_trips = _round_trips(trades_df, eval_index, fee_bps, close_s, high_s, low_s, execution)

    skipped_df = _frame(skipped, SKIPPED_COLUMNS, index, skipped_bars)
    metrics.update({
        "engine": ENGINE,
        "strict": bool(strict),
        "sizing": "volatility" if volatility is not None else "fixed" if fixed > 0 else "percent",
        "position_size_pct": None if fixed > 0 else pct,
        "trade_quantity": fixed,
        "rejected_orders": len(rejected),
        "skipped_buys": int((skipped_df["side"] == "BUY").sum()),
        "skipped_sells": int((skipped_df["side"] == "SELL").sum()),
        "warmup_bars": warmup,
        "signal_min_bars": int(min_bars),
        "data_start": time_formatter(index)(index[0]),
        "pending_order": pending,
        "open_missing_bars": int(missing.sum()),
        "strategy": strategy.name,
        "params": asdict(p),
    })
    closed = round_trips.loc[round_trips["status"] == "closed", "exit_reason"]
    daily_on = protection is not None and protection.daily_limits
    if levels or daily_on or (closed == RISK_STOP_REASON).any():
        reasons = EVENT_EXIT_REASONS + (RISK_DAILY_REASONS if daily_on else ())
        metrics["exit_reasons"] = {r: int((closed == r).sum()) for r in exit_reason_keys(reasons, levels)}
    if lens is not None:
        metrics["lens"] = {"used": bool(levels), **lens_stats}
    if rating_ok is not None:
        metrics["rating_skipped_buys"] = rating_skips[0]
    if volatility is not None:
        metrics["volatility_sizing"] = {"risk_pct": sizer.risk_pct, "atr_mult": sizer.atr_mult,
                                        "atr_window": sizer.atr_window}
    return EventBacktestResult(
        metrics=metrics, equity_curve=equity_curve, trades=trades_df,
        rejected=_frame(rejected, REJECTED_COLUMNS, index, rejected_bars), skipped=skipped_df,
        benchmark_curve=benchmark, round_trips=round_trips, positions=positions, broker_state=broker.to_state(),
        risk_notes=_frame(notes, ["note"], index, note_bars), warmup=warmup_info,
    )


def _round_trips(trades: pd.DataFrame, index: pd.Index, fee_bps: float, close: pd.Series,
                 high: pd.Series | None, low: pd.Series | None, execution: str) -> pd.DataFrame:
    """
    Table of the trades from the real orders. Dates, bars, `gross_pct` and MAE/MFE
    as `round_trip_table`; `quantity`, `fees` and `pnl` from the broker's
    orders; `net_pct` = pnl / (entry notional + commission) (see
    `EventBacktestResult`). The open trade is valued at the last close, with
    the entry commission only.
    """
    table = round_trip_table(trades[["side", "price", "reason"]], index, fee_bps, high=high, low=low,
                             close=close, execution=execution)
    quantity, fees, pnl, net = [], [], [], []
    entry = None
    for side, price, qty, fee in zip(trades["side"], trades["price"], trades["quantity"], trades["fee"]):
        if side == "BUY":
            entry = (price, qty, fee)
            continue
        cost = entry[1] * entry[0] + entry[2]
        profit = qty * price - fee - cost
        quantity.append(entry[1])
        fees.append(entry[2] + fee)
        pnl.append(profit)
        net.append(profit / cost * 100)
        entry = None
    if entry is not None:
        cost = entry[1] * entry[0] + entry[2]
        profit = entry[1] * float(close.iloc[-1]) - cost
        quantity.append(entry[1])
        fees.append(entry[2])
        pnl.append(profit)
        net.append(profit / cost * 100)
    table["quantity"] = np.asarray(quantity, dtype=float)
    table["fees"] = np.asarray(fees, dtype=float)
    table["pnl"] = np.asarray(pnl, dtype=float)
    table["net_pct"] = np.asarray(net, dtype=float)
    return table


def _expected(equity: pd.Series, held, position_size_pct: float, fee_bps: float, initial_capital: float,
              entry_prices=None, quantities=None, same_bar=None) -> tuple[pd.Series, list[float]]:
    """Expected equity and ideal quantities q* = w·E/(P·(1 + c)) per entry (see `expected_event_equity`)."""
    eq = equity.to_numpy(dtype=float)
    h = np.asarray(held, dtype=float)
    if h.shape != eq.shape:
        raise ValueError("held must have the same length as the equity curve.")
    once = np.zeros(eq.shape, dtype=bool) if same_bar is None else np.asarray(same_bar, dtype=bool)
    if once.shape != eq.shape:
        raise ValueError("same_bar must have the same length as the equity curve.")
    w = _check_pct(position_size_pct) / 100
    c = fee_bps / 10_000
    k = 1 - c * c
    exact = entry_prices is not None and quantities is not None
    if exact:
        entry_prices, quantities = list(entry_prices), list(quantities)
    out = np.empty_like(eq)
    q_star: list[float] = []
    trade = -1
    base_vec = base_exp = rho = None
    prev = 0.0
    for i, value in enumerate(eq):
        if (h[i] > 0 and prev == 0) or once[i]:        # entry (even with an exit in the same bar)
            trade += 1
            base_vec = eq[i - 1] if i > 0 else float(initial_capital)
            base_exp = out[i - 1] if i > 0 else float(initial_capital)
            rho = 1.0
            if exact:
                if trade >= len(entry_prices) or trade >= len(quantities):
                    raise ValueError("entry_prices and quantities must have one value per entry.")
                ideal = w * base_exp / (entry_prices[trade] * (1 + c))
                q_star.append(ideal)
                rho = quantities[trade] / ideal
        if h[i] > 0 or prev > 0 or once[i]:            # in position, exit bar or trade in the bar
            g = (value / base_vec - (1 - w)) / w       # growth of the invested share (vectorized)
            out[i] = base_exp * (1 - w * rho + w * rho * g / k)
        else:                                          # out of the market: the equity does not change
            out[i] = out[i - 1] if i > 0 else value
        prev = h[i]
    return pd.Series(out, index=equity.index, name="expected_equity"), q_star


def expected_event_equity(equity: pd.Series, held, *, position_size_pct: float, fee_bps: float,
                          initial_capital: float, entry_prices=None, quantities=None, same_bar=None) -> pd.Series:
    """
    Equity that the event-driven backtest must have, derived from the vectorized one's.

    The two entry commissions differ. With cash E, share w and
    c = fee_bps / 10000, the vectorized one removes w·E·c (`position_path` plus
    `scale_exposure`); the broker buys q* = w·E / (P·(1 + c)) and pays the
    commission on the notional, w·E·c / (1 + c). With G = growth of the invested
    share since entry (the vectorized one's commissions included), in the trade:

        vectorized    V   = (1 − w) + w·G
        broker        V_b = (1 − w) + w·q*·C / (w·E) = (1 − w) + w·G / (1 − c²)

    because q*·C / (w·E) = C / (P·(1 + c)) and G = (C / P)·(1 − c) on the entry
    bar. At the exit the broker collects q*·X·(1 − c), the vectorized one
    multiplies by (X / C)·(1 − c): the ratio stays 1 / (1 − c²) on the invested
    share. Outside the trades the equity stays at the exit value. With w = 1 the
    factor is exactly (1 − c²)^−entries; with w < 1 it lies between 1 and that
    (about w·c² per entry).

    The broker, however, buys the quantity rounded down to the millionth,
    q = ρ·q*: the uninvested cash is E·(1 − w·ρ) and therefore

        V_b = 1 − w·ρ + w·ρ·G / (1 − c²).

    With `entry_prices` (executed entry prices, one per trade) and
    `quantities` (the broker's real quantities) ρ = q / q* is used, with q* computed
    on the expected equity before the entry: the result no longer depends on the
    price (with high prices the rounding matters: with BTC ×1e5 and w = 30% the
    gap would be ~1e-3). Without them, ρ = 1.

    `held` = position per bar of the vectorized one (`signals["in_market"]`
    aligned to the curve). `same_bar` (optional, same length) is true
    on the bars with a trade opened and closed in the same return bar
    (protective exit on the entry bar: there `held` is 0): the bar is an
    entry and an exit together, with the same formula (V_b = 1 − w·ρ +
    w·ρ·G / (1 − c²), G = (X(1 − s) / P_in)·(1 − c)²).
    """
    return _expected(equity, held, position_size_pct, fee_bps, initial_capital, entry_prices, quantities,
                     same_bar)[0]


def parity_report(strategy: BaseStrategy, data: pd.DataFrame, **kw) -> dict:
    """
    Comparison between the event-driven backtest and `BaseStrategy.backtest` on the same
    data, costs, execution rule, start and share (`kw` as
    `run_event_backtest`; `position_size_pct` applies to the vectorized one too).
    The vectorized one starts from the same bar as the event-driven backtest (`start`):
    if a strategy asked for more bars than the warm-up, the vectorized one
    would otherwise use on bar `warmup_bars()` a signal that the strategy rejects the
    data for there (for the strategies in `strategy/` the two bars
    coincide).

    With active stops the comparison also covers the protective exits, including
    those on the entry bar (`same_bar_trades`), and with `lens` it passes it
    to the vectorized one too.

    Returns: `same_trades` (equal dates and sides), `same_reasons` (also the
    reasons), `exit_reasons` (the event-driven backtest's sales by reason),
    `same_bar_trades` (trades opened and closed in the same return bar,
    where `in_market` is 0 but the equity changes), `lens` (the two's counts, if
    passed), `max_price_diff` (maximum absolute gap of the executed prices),
    `max_equity_rel_diff_raw` (maximum relative gap of the equity per bar) and
    `max_equity_rel_diff` (the same against the expected equity of `expected_event_equity`, with the broker's
    real quantities), `max_quantity_gap` (maximum of q* − q, in units: 0–2e-6 if the
    broker rounds down to the millionth as it should), `fee_factor_final`
    (expected with ρ = 1 / vectorized on the last bar), `entries`,
    `pending_order` of the two and `same_pending`, the final equities. The fixed
    quantity and the volatility quantity (`volatility`) have no equivalent in the vectorized one: `ValueError`.
    """
    if _check_quantity(kw.get("trade_quantity", 0.0)) > 0:
        raise ValueError("trade_quantity > 0: the vectorized engine does not model a fixed quantity, no comparison.")
    if kw.get("volatility") is not None:
        raise ValueError(VOLATILITY_PARITY_TEXT)
    ev = run_event_backtest(strategy, data, **kw)
    twin = strategy
    pct = kw.get("position_size_pct")
    if pct is not None:
        twin = copy.copy(strategy)
        twin.params = replace(strategy.params, position_size_pct=_check_pct(pct))
    start = ev.equity_curve.index[0]
    vec = twin.backtest(data, bars_per_year=kw.get("bars_per_year"), start=start, lens=kw.get("lens"),
                        lens_interval=kw.get("lens_interval"))

    vt, et = vec.trades, ev.trades
    same_trades = bool(len(vt) == len(et) and list(vt.index) == list(et.index)
                       and list(vt["side"]) == list(et["side"]))
    same_reasons = bool(same_trades and list(vt["reason"]) == list(et["reason"]))
    m = min(len(vt), len(et))
    price_diff = (float(np.abs(vt["price"].to_numpy()[:m] - et["price"].to_numpy()[:m]).max()) if m else 0.0)

    p = strategy.params
    held = vec.signals["in_market"].to_numpy()[-len(vec.equity_curve):]
    # Entry bars of the vectorized one's BUYs (with `close` the BUY has the date of the previous bar); where the
    # position at the end of the bar is 0 the trade opened and closed in the same bar (protective exit).
    buy_bars = vec.equity_curve.index.get_indexer(vt.index[(vt["side"] == "BUY").to_numpy()])
    buy_bars = buy_bars + (1 if p.execution == "close" else 0)
    same_bar = np.zeros(len(held), dtype=bool)
    inside = buy_bars[(buy_bars >= 0) & (buy_bars < len(held))]
    same_bar[inside[held[inside] == 0]] = True
    w_pct, c_bps, capital = ev.metrics["position_size_pct"], float(p.fee_bps), float(p.initial_capital)
    plain = expected_event_equity(vec.equity_curve, held, position_size_pct=w_pct, fee_bps=c_bps,
                                  initial_capital=capital, same_bar=same_bar)
    v_eq, e_eq = vec.equity_curve.to_numpy(), ev.equity_curve.to_numpy()
    if same_trades:
        buys_v, buys_e = vt[vt["side"] == "BUY"], et[et["side"] == "BUY"]
        expected, ideal = _expected(vec.equity_curve, held, w_pct, c_bps, capital,
                                    buys_v["price"].tolist(), buys_e["quantity"].tolist(), same_bar)
        rel_diff = float(np.abs(e_eq / expected.to_numpy() - 1).max())
        gap = float(max(np.asarray(ideal) - buys_e["quantity"].to_numpy(), default=0.0))
    else:                                              # different trades: the per-bar comparison makes no sense
        expected, rel_diff, gap = plain, float("nan"), float("nan")
    prev = np.concatenate(([0.0], held[:-1]))
    return {
        "engine": ENGINE,
        "execution": p.execution,
        "fee_bps": c_bps,
        "slippage_bps": float(getattr(p, "slippage_bps", 0.0)),
        "position_size_pct": w_pct,
        "start": start.isoformat(),
        "trades": {"vectorized": len(vt), "events": len(et)},
        "same_trades": same_trades,
        "same_reasons": same_reasons,
        "exit_reasons": {r: int((et.loc[et["side"] == "SELL", "reason"] == r).sum())
                         for r in exit_reason_keys(EXIT_REASONS, exit_levels(p))},
        "same_bar_trades": int(same_bar.sum()),
        "max_price_diff": price_diff,
        "max_equity_rel_diff_raw": float(np.abs(e_eq / v_eq - 1).max()),
        "max_equity_rel_diff": rel_diff,
        "max_quantity_gap": gap,
        "fee_factor_final": float(plain.iloc[-1] / v_eq[-1]),
        "entries": int(((held > 0) & (prev == 0)).sum() + same_bar.sum()),
        "pending_order": {"vectorized": vec.metrics["pending_order"], "events": ev.metrics["pending_order"]},
        "same_pending": vec.metrics["pending_order"] == ev.metrics["pending_order"],
        "final_equity": {"vectorized": float(v_eq[-1]), "events": float(e_eq[-1]),
                         "expected_events": float(expected.iloc[-1])},
        "rejected_orders": ev.metrics["rejected_orders"],
        "skipped_buys": ev.metrics["skipped_buys"],
        "skipped_sells": ev.metrics["skipped_sells"],
        **({"lens": {"vectorized": vec.metrics.get("lens"), "events": ev.metrics.get("lens")}}
           if kw.get("lens") is not None else {}),
    }
