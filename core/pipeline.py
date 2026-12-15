"""
core/pipeline.py
================
The bot's four steps, separated (like QuantConnect LEAN's Algorithm
Framework): signal -> `Target` -> `RiskManager` ->
`Sizer` -> `Executor`.

* `Target`: where the strategy wants to be on a symbol (weight 0 = out, 1 = fully in).
* `RiskManager.review`: can stop the orders (`DataGuard`: fallback or old data) or, with
  the protections on, `ProtectionRisk` (in a `ChainedRisk` after `DataGuard`) removes a BUY or
  asks for the exit, with a note that does not suspend the orders.
* `Sizer.size`: how much to buy, from the account's cash and costs (`AccountView`) and, for those who ask for it
  (`VolatilitySizer`), from the volatility of the signal candle (`MarketView`).
* `Executor.execute`: sends the `OrderIntent` to the broker with `place_order` and remembers the last rejection.

The module is pure: no `config`, network, clock or FastAPI, and no import of the
broker or the engine at module level. So the same classes can also serve
an event-driven backtest with a simulated clock. `TradingEngine.run_cycle`
(`core/engine.py`) strings them together.
"""

from __future__ import annotations

import hashlib
import logging
import math
import numbers
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Callable, Protocol

logger = logging.getLogger(__name__)

if TYPE_CHECKING:  # only for the types: really importing them would bring `config` along
    from execution.broker import BaseBroker, Order
    from utils.data_fetcher import DataInfo

# = execution.broker.STATUS_REJECTED (a test checks it): it is not imported, to stay pure.
_REJECTED = "rejected"

# At most this many steps to make a BUY fit in the cash: one or two are enough (rounding).
_MAX_FIT_STEPS = 100

# ------------------------------------- Volatility sizing
# Quantity = cash × risk_pct / 100 × weight / (atr_mult × Wilder ATR of the signal candle), at most
# the `cap_pct` share of the cash (POSITION_SIZE_PCT), rounded down to 6 decimals. Parameter limits and texts
# of the errors and of the skipped BUYs: the same for the bot (SIZER_*), the event-driven backtest, the API and the serverless site.
VOLATILITY_MAX_RISK_PCT = 100.0        # risk_pct: finite number, 0 < x <= 100
VOLATILITY_MAX_ATR_MULT = 100.0        # atr_mult: finite number, 0 < x <= 100
VOLATILITY_MAX_ATR_WINDOW = 500        # atr_window: integer, 1 <= x <= 500
VOLATILITY_DEFAULTS = {"risk_pct": 1.0, "atr_mult": 2.0, "atr_window": 14}     # = Settings() without variables
VOLATILITY_MIN_QTY = 1e-6              # below this quantity (6 decimals) the BUY is skipped
VOLATILITY_NUMBER_TEXT = "{name} must be a finite number greater than 0 and at most {hi:g}, received {value!r}"
VOLATILITY_WINDOW_TEXT = "{name} must be an integer between 1 and {hi}, received {value!r}"
VOLATILITY_COLUMNS_TEXT = "Volatility sizing requires the columns 'high', 'low' and 'close'."
VOLATILITY_ATR_MISSING_TEXT = ("BUY skipped: ATR({window}) of {symbol} not available on the signal candle "
                                                              "(at least {window} candles with high, low and close are needed)")
VOLATILITY_TOO_SMALL_TEXT = ("BUY skipped: with risk {risk_pct:g}% and stop at {atr_mult:g} × ATR {atr!r} the "
                                                          "quantity of {symbol} is below 0.000001")


# ----------------------------------------------------------------- Values
@dataclass(frozen=True)
class Target:
    """Wanted exposure on `symbol`: `weight` in [0, 1] (0 = out of the market, 1 = fully in)."""

    symbol: str
    weight: float
    reason: str = "signal"

    def __post_init__(self) -> None:
        w = self.weight
        if isinstance(w, bool) or not isinstance(w, (int, float)) or not (math.isfinite(w) and 0 <= w <= 1):
            raise ValueError(f"Invalid target weight: {w!r} (a number between 0 and 1 was expected)")


def target_from_signal(symbol: str, signal) -> Target:
    """Strategy signal (1 = long, 0 = flat) -> `Target`. Other values: `ValueError`."""
    if signal == 1:
        return Target(symbol, 1.0)
    if signal == 0:
        return Target(symbol, 0.0)
    raise ValueError(f"Invalid signal for {symbol}: {signal!r} (0 or 1 expected)")


@dataclass(frozen=True)
class AccountView:
    """
    What is needed for sizing: exact cash and position (None if the
    broker does not expose them or they were not read), the broker's costs.
    """

    cash: float | None
    position: float | None
    fee_bps: float
    slippage_bps: float


def account_view(broker: Any, symbol: str, *, fee_bps: float, slippage_bps: float,
                 position: float | None = None, read_cash: bool = True,
                 read_position: bool = True) -> AccountView:
    """
    View of the account for `symbol`. The cash is the broker's exact one
    (`broker.cash`) if there is one: `get_account()`'s is rounded to 2
    decimals and, rounded up, a 100% BUY would ask for more than what is
    available. Fee and slippage are the broker's; `fee_bps` and
    `slippage_bps` apply only if the broker does not have them.

    With a real broker every read is a network request: an already
    known `position` avoids `get_position`, and `read_cash=False` / `read_position=False`
    leave None what is not needed.
    """
    cash = getattr(broker, "cash", None) if read_cash else None
    if cash is None and read_cash:
        try:
            cash = float(broker.get_account()["cash"])
        except (NotImplementedError, KeyError):
            cash = None
    if position is None and read_position:
        position = broker.get_position(symbol)
    return AccountView(
        cash=cash,
        position=position,
        fee_bps=getattr(broker, "fee_bps", fee_bps),
        slippage_bps=getattr(broker, "slippage_bps", slippage_bps),
    )


@dataclass(frozen=True)
class OrderIntent:
    """Order decided but not yet sent. `reference_price` is the market price."""

    symbol: str
    side: str            # "BUY" | "SELL"
    quantity: float
    reference_price: float
    reason: str = "signal"


@dataclass(frozen=True)
class Sizing:
    """Result of the sizing: the order to send, or None and the reason (`skipped`)."""

    intent: OrderIntent | None
    skipped: str | None = None


@dataclass(frozen=True)
class MarketView:
    """
    Volatility of the signal candle for sizing: `atr` = Wilder ATR
    of the last closed candle on which the decision is made (None if there is none or it is not finite), `bar` = its ISO date.
    Never the candle being formed (bot) nor the execution one (backtest with `next_open`): no look-ahead.
    """

    atr: float | None = None
    bar: str | None = None


def exit_intent(target: Target, position: float, price: float) -> OrderIntent:
    """Complete exit (target at weight 0 with an open position): everything is sold, long-only."""
    return OrderIntent(target.symbol, "SELL", position, price, target.reason)


# ---------------------------------------------------------- Sizing
class Sizer(Protocol):
    # Optional: False if the sizer does not use the cash (the engine then does not read it).
    needs_cash: bool

    def size(self, target: Target, price: float, account: AccountView,
             market: MarketView | None = None) -> Sizing:
        """
        Quantity to buy to enter `target` at price `price`. `market` (volatility of the signal
        candle) is passed by the caller only if the sizer has `market_view` (`VolatilitySizer`): the
        three-argument sizers keep working.
        """
        ...


def fit_quantity(qty: float, fill: float, fee_bps: float, budget: float) -> float:
    """
    Reduces `qty` until the order fits in `budget` with the same computation as the
    PaperBroker (value at the executed price `fill` plus fee).

    Each step removes one millionth; if the quantity is so large that the
    result, rounded to 6 decimals, does not decrease (tiny prices: from 2^32
    up the float's gap is close to or above 1e-6), it moves to the previous
    float. After `_MAX_FIT_STEPS` steps it gives up and returns 0.0,
    never an endless loop: the caller records the reason.
    """
    for _ in range(_MAX_FIT_STEPS):
        if qty <= 0:
            return 0.0
        notional = qty * fill
        if notional + notional * fee_bps / 10_000 <= budget:
            return qty
        nxt = round(qty - 1e-6, 6)
        qty = nxt if nxt < qty else math.nextafter(qty, 0.0)
    return 0.0


_NO_CASH_TEXT = "BUY skipped: the broker does not expose the available cash"


def _cash_cap(cash: float, pct: float, target: Target, price: float,
              account: AccountView) -> tuple[float, float, float, float]:
    """
    (executed price, fee_bps, budget, maximum unrounded quantity) for the `pct`% share of the cash
    (limited to 0-100) times the target's weight. The executed price is price·(1 + slippage) and the fee is
    paid on that, so one unit costs price·(1 + s)·(1 + fee).
    """
    share = min(max(pct, 0.0), 100.0) / 100
    fee_bps = account.fee_bps
    fill = price * (1 + account.slippage_bps / 10_000)
    budget = cash * share * target.weight
    return fill, fee_bps, budget, budget / (fill * (1 + fee_bps / 10_000))


def stop_distance(fill: float, *, strategy_stop_pct: float | None = None, risk_stop_pct: float | None = None,
                  atr: float | None = None, atr_mult: float | None = None) -> float | None:
    """
    Distance from the entry price `fill` to the nearest stop level: the minimum among the
    strategy's stop (STOP_LOSS_PCT), the protections' stop (RISK_STOP_LOSS_PCT) and the ATR stop of the
    «volatility» sizing (`atr_mult` × `atr`), counting only those that are on (> 0 and finite). None if there is none.
    """
    found = []
    for pct in (strategy_stop_pct, risk_stop_pct):
        if _real_number(pct) and math.isfinite(pct) and pct > 0:
            found.append(fill * pct / 100)
    if _real_number(atr) and _real_number(atr_mult) and math.isfinite(atr) and math.isfinite(atr_mult):
        if atr > 0 and atr_mult > 0:
            found.append(atr * atr_mult)
    return min(found) if found else None


def _no_liquidity(target: Target, price: float, budget: float) -> str:
    return f"Insufficient cash to buy {target.symbol} @ {price!r}: available {budget:.2f}"


def _fitted(fit, target: Target, price: float, qty: float, fill: float, fee_bps: float, budget: float) -> Sizing:
    """Same computation as the broker: if floating-point rounding exceeds the budget, it goes down a little."""
    fitted = fit(qty, fill, fee_bps, budget)
    if fitted <= 0:
        return Sizing(None, f"BUY cannot be sized: the quantity {qty!r} of {target.symbol} @ {fill!r} "
                                                        f"(fee {fee_bps} bps) does not fit in {budget!r} after {_MAX_FIT_STEPS} reductions")
    return Sizing(OrderIntent(target.symbol, "BUY", fitted, price, target.reason))


class PercentOfCashSizer:
    """
    Buys with `pct`% of the cash (limited to 0-100), multiplied by the target's
    weight, net of fee and slippage, rounding down to
    6 decimals (`POSITION_SIZE_PCT`). `fit` is the function that makes the
    quantity fit in the budget (normally `fit_quantity`).
    """

    needs_cash = True

    def __init__(self, pct: float, fit: Callable[[float, float, float, float], float] | None = None) -> None:
        self.pct = pct
        self._fit = fit or fit_quantity

    def size(self, target: Target, price: float, account: AccountView,
             market: MarketView | None = None) -> Sizing:
        # `market` is not needed: the share of the cash does not depend on volatility.
        cash = account.cash
        if cash is None:
            return Sizing(None, _NO_CASH_TEXT)
        fill, fee_bps, budget, cap_qty = _cash_cap(cash, self.pct, target, price, account)
        qty = int(cap_qty * 1e6) / 1e6
        if qty <= 0:
            return Sizing(None, _no_liquidity(target, price, budget))
        return _fitted(self._fit, target, price, qty, fill, fee_bps, budget)


class FixedQuantitySizer:
    """Always buys `quantity` units, times the target's weight (`TRADE_QUANTITY`); the cash does not count."""

    needs_cash = False

    def __init__(self, quantity: float) -> None:
        if not (isinstance(quantity, (int, float)) and not isinstance(quantity, bool)
                and math.isfinite(quantity) and quantity > 0):
            raise ValueError(f"Invalid fixed quantity: {quantity!r} (a finite number > 0 was expected)")
        self.quantity = quantity

    def size(self, target: Target, price: float, account: AccountView,
             market: MarketView | None = None) -> Sizing:
        qty = self.quantity if target.weight == 1 else self.quantity * target.weight
        if qty <= 0:
            return Sizing(None, f"BUY skipped: zero quantity for {target.symbol}")
        return Sizing(OrderIntent(target.symbol, "BUY", qty, price, target.reason))


def _real_number(value) -> bool:
    """Real number (also NumPy), not a boolean or text."""
    return isinstance(value, numbers.Real) and not isinstance(value, bool) and type(value).__name__ != "bool_"


def check_volatility_number(name: str, value, hi: float) -> float:
    """finite `value`, 0 < value <= hi; otherwise `ValueError` with VOLATILITY_NUMBER_TEXT and the name."""
    ok = _real_number(value)
    if ok:
        try:
            ok = math.isfinite(value) and 0 < value <= hi
        except (OverflowError, TypeError):
            ok = False
    if not ok:
        raise ValueError(VOLATILITY_NUMBER_TEXT.format(name=name, hi=hi, value=value))
    return float(value)


def check_volatility_window(name: str, value, hi: int = VOLATILITY_MAX_ATR_WINDOW) -> int:
    """Integer (also NumPy) in [1, hi], no booleans or decimals (14.0 included); otherwise `ValueError`."""
    ok = isinstance(value, numbers.Integral) and not isinstance(value, bool) and type(value).__name__ != "bool_"
    if not (ok and 1 <= value <= hi):
        raise ValueError(VOLATILITY_WINDOW_TEXT.format(name=name, hi=hi, value=value))
    return int(value)


class VolatilitySizer:
    """
    Fixed risk per trade (`SIZER=volatility`): at every BUY `risk_pct`%
    of the cash is risked with a theoretical stop at `atr_mult` × Wilder ATR (`atr_window` candles) of the
    signal candle, therefore

        quantity = cash × risk_pct / 100 × weight / (atr_mult × ATR)

    at most the `cap_pct`% share of the cash (POSITION_SIZE_PCT, limited to 0-100 as in
    `PercentOfCashSizer`), net of fee and slippage, rounded down to 6 decimals. It is the rule of the
    stop on ATR multiples (for example Plus500's guide on placing the stop with the ATR) combined
    with risk sizing (TradeTracer: share of the portfolio at risk divided by the stop's distance,
    rounded down); formula and code written here from scratch.

    The risk capital is the cash: the BUY starts only from a null position, when the cash is the equity. The
    stop is only theoretical (it is used for sizing): the bot does not place it and the backtest does not apply it.

    The ATR arrives in `market` (`MarketView`): the bot computes it on the closed candles (`market_view`) and the
    event-driven backtest on the signal candle (`atr_series` on the whole series, read at the signal
    bar); without an ATR (fewer than `atr_window` candles, NaN, negative or infinite) the BUY is skipped with the reason.
    ATR = 0 (flat prices): the risk does not limit, the cap rules. `fit` makes the quantity fit in the budget
    (normally `fit_quantity`).
    """

    needs_cash = True

    def __init__(self, risk_pct: float, atr_mult: float, atr_window: int, cap_pct: float,
                 fit: Callable[[float, float, float, float], float] | None = None) -> None:
        self.risk_pct = check_volatility_number("risk_pct", risk_pct, VOLATILITY_MAX_RISK_PCT)
        self.atr_mult = check_volatility_number("atr_mult", atr_mult, VOLATILITY_MAX_ATR_MULT)
        self.atr_window = check_volatility_window("atr_window", atr_window)
        ok = _real_number(cap_pct)
        if ok:
            try:
                ok = math.isfinite(cap_pct)
            except (OverflowError, TypeError):
                ok = False
        if not ok:
            raise ValueError(f"cap_pct must be a finite number, received {cap_pct!r}")
        self.cap_pct = min(max(float(cap_pct), 0.0), 100.0)
        self._fit = fit or fit_quantity

    def atr_series(self, frame) -> "Any":
        """Wilder ATR (`strategy.indicators.atr`) on the whole series passed; high, low and close are needed."""
        if not {"high", "low", "close"} <= set(frame.columns):
            raise ValueError(VOLATILITY_COLUMNS_TEXT)
        from strategy.indicators import atr            # here: the module stays pure and light to import

        return atr(frame["high"], frame["low"], frame["close"], self.atr_window)

    def market_view(self, closed) -> MarketView:
        """Volatility of the last candle of `closed` (the bot's closed candles): no look-ahead."""
        if not len(closed):
            return MarketView(None, None)
        last = float(self.atr_series(closed).iloc[-1])
        bar = closed.index[-1]
        return MarketView(last if math.isfinite(last) else None,
                          bar.isoformat() if hasattr(bar, "isoformat") else str(bar))

    def size(self, target: Target, price: float, account: AccountView,
             market: MarketView | None = None) -> Sizing:
        cash = account.cash
        if cash is None:
            return Sizing(None, _NO_CASH_TEXT)
        value = market.atr if market is not None else None
        ok = _real_number(value)
        if ok:
            ok = math.isfinite(value) and value >= 0
        if not ok:
            return Sizing(None, VOLATILITY_ATR_MISSING_TEXT.format(window=self.atr_window, symbol=target.symbol))
        fill, fee_bps, budget, cap_qty = _cash_cap(cash, self.cap_pct, target, price, account)
        stop = self.atr_mult * float(value)
        risk_qty = cash * self.risk_pct / 100 * target.weight / stop if stop > 0 else math.inf
        qty = int(min(cap_qty, risk_qty) * 1e6) / 1e6
        if qty <= 0:
            if cap_qty <= risk_qty:                    # the cap rules: the cash is missing, it is not the risk
                return Sizing(None, _no_liquidity(target, price, budget))
            return Sizing(None, VOLATILITY_TOO_SMALL_TEXT.format(risk_pct=self.risk_pct, atr_mult=self.atr_mult,
                                                                 atr=float(value), symbol=target.symbol))
        return _fitted(self._fit, target, price, qty, fill, fee_bps, budget)


def sizer_from_settings(cfg: Any, fit: Callable[[float, float, float, float], float] | None = None) -> Sizer:
    """
    The configuration's sizer (`SIZER`, `getattr` for hand-built configurations):
    `volatility` = `VolatilitySizer` (SIZER_RISK_PCT, SIZER_ATR_MULT, SIZER_ATR_WINDOW, cap
    POSITION_SIZE_PCT); `fixed`, or `auto` (default) with `trade_quantity` > 0 = fixed quantity;
    otherwise share of the cash (`auto` is the bot as always).
    """
    sizer = str(getattr(cfg, "sizer", "auto") or "auto")
    if sizer == "volatility":
        return VolatilitySizer(cfg.sizer_risk_pct, cfg.sizer_atr_mult, cfg.sizer_atr_window, cfg.position_size_pct,
                               fit=fit)
    if sizer == "fixed" or (sizer == "auto" and cfg.trade_quantity > 0):
        return FixedQuantitySizer(cfg.trade_quantity)
    return PercentOfCashSizer(cfg.position_size_pct, fit=fit)


# ------------------------------------------------------------------ Risk
@dataclass(frozen=True)
class RiskContext:
    """
    What the risk check can look at: where the data comes from, price, account.

    Optional fields (None if the caller does not know them):
    * `bar`: ISO date of the closed candle on which the decision is made;
    * `equity`: cash + position × price, with the broker's exact values;
    * `entry_price`: executed price of the BUY that opened the position (None if flat).
    """

    data_info: "DataInfo | None" = None
    price: float | None = None
    account: AccountView | None = None
    bar: str | None = None
    equity: float | None = None
    entry_price: float | None = None


@dataclass(frozen=True)
class RiskDecision:
    """
    Target (possibly corrected) and, if the orders must be stopped, the reason.

    `blocked` suspends the orders (like `DataGuard`: it counts in the blocked cycles).
    `note` is only information and does NOT suspend anything: a wanted protection
    (pause, stop) that prevents a BUY returns `target` None (or weight 0 for
    the stop) plus `note`, never `blocked`.
    """

    target: Target | None
    blocked: str | None = None
    note: str | None = None


class RiskManager(Protocol):
    def review(self, target: Target | None, context: RiskContext) -> RiskDecision:
        """
        Corrected target and reason for the block. It must accept `target` None (signal
        without a target) and a `context` with `price` and `account` None: `/api/status`
        calls it that way to say whether the orders are suspended (if it raises, the state
        reports «check not available»).
        """
        ...


class NoRisk:
    """No check: the target passes as it is."""

    def review(self, target: Target | None, context: RiskContext) -> RiskDecision:
        return RiskDecision(target, None)


class DataGuard:
    """
    No orders with fallback data (mock instead of Yahoo) or old data: the
    rule, `utils.data_fetcher.order_block_reason`. It is
    the bot's only check. `check` replaces that function (tests,
    simulated clock); without it, it is imported here, not at module level.
    """

    def __init__(self, check: Callable[["DataInfo"], str | None] | None = None) -> None:
        if check is None:
            from utils.data_fetcher import order_block_reason as check
        self._check = check

    def review(self, target: Target | None, context: RiskContext) -> RiskDecision:
        return RiskDecision(target, self._check(context.data_info))


class ChainedRisk:
    """
    Several checks in a row (normally `DataGuard`, then `ProtectionRisk`): the target corrected by
    one goes to the next, the notes are joined with «; ». The first that suspends the orders
    (`blocked`) stops the chain: with fallback or old data the protections look at neither prices
    nor equity (they would be the wrong ones) and do not count that candle.
    """

    def __init__(self, *managers: RiskManager) -> None:
        self.managers = managers

    def review(self, target: Target | None, context: RiskContext) -> RiskDecision:
        notes: list[str] = []
        for manager in self.managers:
            decision = manager.review(target, context)
            if decision.note:
                notes.append(decision.note)
            if decision.blocked:
                return RiskDecision(decision.target, decision.blocked, "; ".join(notes) or None)
            target = decision.target
        return RiskDecision(target, None, "; ".join(notes) or None)


def find_protection(risk: Any) -> "ProtectionRisk | None":
    """The `ProtectionRisk` inside `risk` (itself or in a `ChainedRisk`), or None."""
    if isinstance(risk, ProtectionRisk):
        return risk
    for manager in getattr(risk, "managers", ()) if isinstance(risk, ChainedRisk) else ():
        found = find_protection(manager)
        if found is not None:
            return found
    return None


def _percent(name: str, value) -> float:
    """Percentage in [0, 100): 0 = off. Otherwise `ValueError` with the parameter's name."""
    ok = isinstance(value, (int, float)) and not isinstance(value, bool)
    if not (ok and math.isfinite(value) and 0 <= value < 100):
        raise ValueError(f"{name} must be a finite number between 0 (off) and 100 (excluded), received {value!r}")
    return float(value)


_PAUSE_REASONS = ("drawdown", "loss")
# Maximum pause (RISK_COOLDOWN_BARS): beyond that, it is almost certainly a typo (10,000 hourly candles ≈ 14 months).
MAX_COOLDOWN_BARS = 10_000
# Reason for the bot protections' stop: different from the strategy stops' "stop_loss"
# (inside the candle, at the level), it ends up on the order and in the history.
RISK_STOP_REASON = "risk_stop_loss"
# Reasons for the day's limits and for the day's loss budget.
RISK_DAILY_LOSS_REASON = "risk_daily_loss"
RISK_DAILY_PROFIT_REASON = "risk_daily_profit"
RISK_DAILY_BUDGET_REASON = "risk_daily_budget"
RISK_DAILY_REASONS = (RISK_DAILY_LOSS_REASON, RISK_DAILY_PROFIT_REASON)
_DAILY_HITS = {"loss": RISK_DAILY_LOSS_REASON, "profit": RISK_DAILY_PROFIT_REASON}
_PCT_EPS = 1e-9             # float tolerance on the comparison with the day's limits (percentage points)
DAILY_BUDGET_NO_STOP_NOTE = "day budget cannot be computed without a stop"
_BUDGET_EPS = 1e-9          # float tolerance in the comparison with the limit (fraction of the day's equity)


class ProtectionRisk:
    """
    Bot protections. They never suspend the orders (`blocked` stays
    None, otherwise they would count among the blocked cycles and send false e-mails): they prevent
    a BUY by returning `target` None, or ask for the exit with a weight-0 target, always with a
    `note` that says why.

    * **Drawdown** (`max_drawdown_pct` > 0): peak on `context.equity`; if the equity drops by
      `max_drawdown_pct`% or more below the peak, a pause of `cooldown_bars` candles for new
      BUYs only (an open position is not sold, a 0 signal sells as always). Candles are
      counted on distinct `context.bar`, not on cycles: the pause applies to the event's candle
      and to the `cooldown_bars` candles after. During the drawdown pause the peak is not
      updated; when the pause ends it restarts from the equity of that moment. A drawdown during a loss
      pause turns it into a drawdown pause (see `_start_pause`): every pause ends.
    * **Closing at a loss** (`cooldown_bars` > 0): position gone from > 0 to 0 with equity
      below the one before the purchase (fees included) → same pause (reason "loss").
    * **Bot stop** (`stop_loss_pct` > 0): with an open position and an evaluated signal, if the
      cycle's price is ≤ `entry_price`·(1 − stop_loss_pct/100) → target at weight 0 with reason
      "risk_stop_loss": the exit is a normal SELL, at the cycle's market price and with the
      fee, and the reason stays on the order.
      Then no re-entry until the signal goes back to 0. (The stop inside the candle, at the level,
      is the strategy's stop, STOP_LOSS_PCT: `StrategyExits`, the backtest's rule.)
    * **Day limits** (`daily_loss_pct`, `daily_profit_pct` > 0): the day's result =
      current equity / equity at the close of the day's first closed candle − 1 (day of
      `utils.market_calendar.session_day`: UTC date, or the `calendar` exchange's session). When a limit is reached
      (≥) with an open position → target at weight 0 with reason "risk_daily_loss" or "risk_daily_profit" (SELL at the
      cycle's price); until the day changes no new BUYs. With daily candles it never triggers.
      If the bot stop also triggers in the same cycle, the stop wins (`risk_stop_loss`). With `stop_known`
      (there is at least one stop) a BUY stopped by the day's loss carries the reason "risk_daily_budget".

    Without price, equity or position (for example `/api/status`, which calls `review(None, …)`)
    nothing changes. The state comes and goes through `to_state` / `load_state` (bot without a VM).
    """

    def __init__(self, max_drawdown_pct: float = 0.0, cooldown_bars: int = 0, stop_loss_pct: float = 0.0,
                 daily_loss_pct: float = 0.0, daily_profit_pct: float = 0.0, calendar: str | None = None) -> None:
        self.max_drawdown_pct = _percent("max_drawdown_pct", max_drawdown_pct)
        self.stop_loss_pct = _percent("stop_loss_pct", stop_loss_pct)
        self.daily_loss_pct = _percent("daily_loss_pct", daily_loss_pct)
        self.daily_profit_pct = _percent("daily_profit_pct", daily_profit_pct)
        self.calendar = calendar                  # calendar from `utils.market_calendar.exchange_for` (None = UTC date)
        # Set by whoever builds bot and backtest: there is at least one stop on (STOP_LOSS_PCT, RISK_STOP_LOSS_PCT
        # or the «volatility» sizing's ATR stop), so the budget can be computed.
        self.stop_known = False
        if isinstance(cooldown_bars, bool) or not isinstance(cooldown_bars, int) or \
                not 0 <= cooldown_bars <= MAX_COOLDOWN_BARS:
            raise ValueError(f"cooldown_bars must be an integer between 0 and {MAX_COOLDOWN_BARS}, received {cooldown_bars!r}")
        if self.max_drawdown_pct > 0 and cooldown_bars < 1:
            raise ValueError("with max_drawdown_pct > 0 cooldown_bars ≥ 1 is required (the pause after the drawdown)")
        self.cooldown_bars = cooldown_bars
        self._reset()

    def _reset(self) -> None:
        self.peak_equity: float | None = None
        self.pause_reason: str | None = None
        self.pause_bars_left = 0
        self.last_bar: str | None = None
        self.stopped_out = False
        self.was_long = False
        self.entry_equity: float | None = None
        self.last_equity: float | None = None
        self.last_note: str | None = None
        self.day: str | None = None
        self.day_start_equity: float | None = None
        self.daily_hit: str | None = None          # None, "loss" or "profit": limit reached on this day
        self.daily_budget_note: str | None = None  # last outcome of the day's budget

    @classmethod
    def from_settings(cls, cfg: Any) -> "ProtectionRisk | None":
        """The configuration's protections, or None if they are all off (the bot as always)."""
        risk = cls(float(getattr(cfg, "risk_max_drawdown_pct", 0.0) or 0.0),
                   int(getattr(cfg, "risk_cooldown_bars", 0) or 0),
                   float(getattr(cfg, "risk_stop_loss_pct", 0.0) or 0.0),
                   float(getattr(cfg, "risk_daily_loss_pct", 0.0) or 0.0),
                   float(getattr(cfg, "risk_daily_profit_pct", 0.0) or 0.0))
        if risk.daily_loss_pct > 0 or risk.daily_profit_pct > 0:
            from utils.market_calendar import exchange_for      # only with a limit on (on the site it may be missing)
            risk.calendar = exchange_for(getattr(cfg, "symbol", None))
        return risk if risk.enabled else None

    @property
    def enabled(self) -> bool:
        return (self.max_drawdown_pct > 0 or self.cooldown_bars > 0 or self.stop_loss_pct > 0
                or self.daily_limits)

    @property
    def daily_limits(self) -> bool:
        return self.daily_loss_pct > 0 or self.daily_profit_pct > 0

    def _session_day(self, bar: str) -> str:
        try:
            from utils.market_calendar import session_day
        except ImportError:                                     # site without the module: UTC date
            return str(bar)[:10]
        return session_day(bar, self.calendar)

    def _day_return_pct(self) -> float | None:
        if self.day_start_equity is None or self.last_equity is None or self.day_start_equity <= 0:
            return None
        return (self.last_equity / self.day_start_equity - 1) * 100

    def _daily_check(self, bar: str | None, equity: float, notes: list) -> None:
        """Day, reference equity and limits: the first limit reached stays until the day changes."""
        if not self.daily_limits or bar is None:
            return
        day = self._session_day(bar)
        if day != self.day:
            self.day, self.day_start_equity, self.daily_hit = day, equity, None
        if self.daily_hit is not None or not self.day_start_equity or self.day_start_equity <= 0:
            return
        result = (equity / self.day_start_equity - 1) * 100
        if self.daily_loss_pct > 0 and result <= -self.daily_loss_pct + _PCT_EPS:
            self.daily_hit = "loss"
            notes.append(f"daily loss limit reached ({RISK_DAILY_LOSS_REASON}): {result:.2f}% "
                                                  f"on day {day} (limit {self.daily_loss_pct:g}%)")
        elif self.daily_profit_pct > 0 and result >= self.daily_profit_pct - _PCT_EPS:
            self.daily_hit = "profit"
            notes.append(f"daily profit limit reached ({RISK_DAILY_PROFIT_REASON}): +{result:.2f}% "
                                                  f"on day {day} (limit {self.daily_profit_pct:g}%)")
    @property
    def paused(self) -> bool:
        return self.pause_reason is not None

    # ------------------------------------------------------------ Decision
    def _start_pause(self, reason: str) -> None:
        """
        Pause of `cooldown_bars` candles. Already paused: it extends to `cooldown_bars`, and a drawdown
        turns a «loss» pause into a «drawdown» one (peak frozen, then it restarts at the end of the pause). Without
        this a «loss» pause with the equity below the peak extended itself at every candle forever:
        the drawdown was rechecked, but the peak never restarted. This way every pause ends: a
        «loss» becomes «drawdown» at most once, and the «drawdown» resets the peak when it ends.
        """
        if self.paused:
            self.pause_bars_left = max(self.pause_bars_left, self.cooldown_bars)
            if reason == "drawdown":
                self.pause_reason = "drawdown"
        else:
            self.pause_reason, self.pause_bars_left = reason, self.cooldown_bars

    def _drawdown(self, equity: float | None = None) -> float | None:
        equity = self.last_equity if equity is None else equity
        if self.peak_equity is None or equity is None or self.peak_equity <= 0:
            return None
        return max(0.0, (self.peak_equity - equity) / self.peak_equity * 100)

    def review(self, target: Target | None, context: RiskContext) -> RiskDecision:
        account = context.account
        price, equity = context.price, context.equity
        position = account.position if account is not None else None
        if not self.enabled or price is None or equity is None or position is None:
            return RiskDecision(target, None, None)
        notes: list[str] = []

        # 1. Pause candles: counted once per new closed candle.
        bar = context.bar
        if bar is not None and bar != self.last_bar:
            if self.paused:
                if self.pause_bars_left == 0:
                    if self.pause_reason == "drawdown":
                        self.peak_equity = equity          # the peak restarts from here
                    self.pause_reason = None
                else:
                    self.pause_bars_left -= 1
            self.last_bar = bar

        # 2. Entry and closing at a loss.
        long_now = position > 0
        if self.was_long and not long_now:
            if self.cooldown_bars > 0 and self.entry_equity is not None and equity < self.entry_equity:
                self._start_pause("loss")
                notes.append(f"pause after a losing close (equity {equity:.2f} below {self.entry_equity:.2f} "
                                                          f"before the purchase): no new BUYs for {self.cooldown_bars} candles")
            self.entry_equity = None
        elif long_now and not self.was_long:
            self.entry_equity = self.last_equity if self.last_equity is not None else equity
        self.was_long = long_now

        # 3. Drawdown from the peak (not during a drawdown pause).
        if self.max_drawdown_pct > 0 and self.pause_reason != "drawdown":
            self.peak_equity = equity if self.peak_equity is None else max(self.peak_equity, equity)
            dd = self._drawdown(equity)
            if dd is not None and dd >= self.max_drawdown_pct:
                self._start_pause("drawdown")
                notes.append(f"drawdown pause: {dd:.2f}% from the peak {self.peak_equity:.2f} (maximum "
                                                          f"{self.max_drawdown_pct:g}%): no new BUYs for {self.cooldown_bars} candles")
        self._daily_check(bar, equity, notes)
        self.last_equity = equity

        # 4. Bot stop and re-entry after the stop.
        entry = context.entry_price
        if target is not None:
            if self.stop_loss_pct > 0 and long_now and entry is not None and entry > 0:
                level = entry * (1 - self.stop_loss_pct / 100)
                if price <= level:
                    self.stopped_out = True
                    notes.append(f"stop loss: price {price!r} ≤ {level!r} (entry {entry!r} − "
                                                                  f"{self.stop_loss_pct:g}%): sale at market price")
                    target = Target(target.symbol, 0.0, RISK_STOP_REASON)
            if target.weight == 0 and target.reason != RISK_STOP_REASON:
                self.stopped_out = False           # the signal went back to 0: re-entry possible
            elif target.weight > 0 and not long_now:
                if self.stopped_out:
                    notes.append("BUY not sent: after the stop it re-enters only when the signal returns to 0")
                    target = None
                elif self.paused:
                    why = "drawdown" if self.pause_reason == "drawdown" else "losing close"
                    notes.append(f"BUY not sent: pause for {why}, {self.pause_bars_left} more candles "
                                                                  "after this one")
                    target = None
            if target is not None and self.daily_hit is not None:
                reason = _DAILY_HITS[self.daily_hit]
                if long_now and target.reason != RISK_STOP_REASON:
                    target = Target(target.symbol, 0.0, reason)       # sale at the cycle's price
                elif target.weight > 0 and not long_now:
                    if self.daily_hit == "loss" and self.stop_known:
                        reason = RISK_DAILY_BUDGET_REASON
                    notes.append(f"BUY not sent ({reason}): daily limit reached, resumes from the "
                                                                  "first candle of the next day")
                    target = None

        note = "; ".join(notes) or None
        if note:
            self.last_note = note
        return RiskDecision(target, None, note)

    # ------------------------------------------------- Day's loss budget
    def daily_budget(self, intent: "OrderIntent", fill: float,
                     distance: float | None) -> "tuple[OrderIntent | None, str | None, str | None]":
        """
        Before a BUY, with `daily_loss_pct` on: day_loss = max(0, 1 − equity / equity at the start of the
        day), new_risk = quantity × `distance` / equity at the start of the day (`distance` = distance of the
        nearest stop, `stop_distance`). If the sum exceeds the limit the quantity goes down until it fits
        (rounded down to 6 decimals, then `fit_quantity` on the risk); if it stays 0 or below `VOLATILITY_MIN_QTY` the BUY
        is skipped with the reason "risk_daily_budget". Without a stop (`distance` None) it is not checked and the note says so.
        Returns (order or None, note or None, reason for the skip or None); with the limit off (or without a
        day started) the order passes as it is. `fill` is the entry's executed price (with slippage).
        """
        if self.daily_loss_pct <= 0 or intent.side != "BUY":
            return intent, None, None
        if distance is None or not (math.isfinite(distance) and distance > 0):
            self.daily_budget_note = DAILY_BUDGET_NO_STOP_NOTE
            return intent, DAILY_BUDGET_NO_STOP_NOTE, None
        start, equity = self.day_start_equity, self.last_equity
        if start is None or equity is None or start <= 0:
            return intent, None, None
        limit = self.daily_loss_pct / 100
        lost = max(0.0, 1 - equity / start)
        new_risk = intent.quantity * distance / start
        if lost + new_risk <= limit + _BUDGET_EPS:
            self.daily_budget_note = None
            return intent, None, None
        room = (limit - lost) * start                                 # loss still allowed, in currency
        qty = 0.0
        if room > 0:
            # Rounded down to 6 decimals, with float tolerance (0.4999999999999986 is 0.5); then within the budget.
            qty = int(min(intent.quantity, room / distance) * 1e6 + 1e-6) / 1e6
            qty = fit_quantity(qty, distance, 0.0, room * (1 + 1e-9))
        text = (f"day loss {lost * 100:.2f}% + risk of the new purchase {new_risk * 100:.2f}% "
                                f"beyond the limit {self.daily_loss_pct:g}%")
        if qty <= 0 or qty < VOLATILITY_MIN_QTY:
            note = f"BUY skipped ({RISK_DAILY_BUDGET_REASON}): {text}"
            self.daily_budget_note = note
            return None, note, RISK_DAILY_BUDGET_REASON
        note = (f"quantity reduced from {intent.quantity:g} to {qty:g} ({RISK_DAILY_BUDGET_REASON}): {text}")
        self.daily_budget_note = note
        return replace(intent, quantity=qty), note, None

    # ------------------------------------------------------------- State
    def status(self) -> dict:
        """For `/api/status["risk"]`: configuration, peak, drawdown and pause."""
        dd = self._drawdown()
        out = {
            "max_drawdown_pct": self.max_drawdown_pct,
            "cooldown_bars": self.cooldown_bars,
            "stop_loss_pct": self.stop_loss_pct,
            "peak_equity": None if self.peak_equity is None else round(self.peak_equity, 2),
            "drawdown_pct": None if dd is None else round(dd, 2),
            "paused": self.paused,
            "pause_reason": self.pause_reason,
            "pause_bars_left": self.pause_bars_left if self.paused else 0,
            "stopped_out": self.stopped_out,
            "last_note": self.last_note,
        }
        if self.daily_limits:
            # Only with a limit on: when off, the keys are the usual ones.
            ret = self._day_return_pct()
            out.update({"daily_loss_pct": self.daily_loss_pct, "daily_profit_pct": self.daily_profit_pct,
                        "day": self.day, "day_start_equity": None if self.day_start_equity is None
                        else round(self.day_start_equity, 2),
                        "day_return_pct": None if ret is None else round(ret, 2), "daily_hit": self.daily_hit})
            if self.daily_loss_pct > 0:
                out["daily_budget"] = self.daily_budget_note
        return out

    def to_state(self) -> dict:
        """JSON-serializable state (the bot's status.json without a VM, optional archive)."""
        out = {"version": 1, "peak_equity": self.peak_equity, "pause_reason": self.pause_reason,
               "pause_bars_left": self.pause_bars_left, "last_bar": self.last_bar,
               "stopped_out": self.stopped_out, "was_long": self.was_long,
               "entry_equity": self.entry_equity, "last_equity": self.last_equity, "last_note": self.last_note}
        if self.daily_limits:                       # optional keys: without limits the state is the one from before
            out.update({"day": self.day, "day_start_equity": self.day_start_equity, "daily_hit": self.daily_hit})
        return out

    def load_state(self, state: Any) -> None:
        """
        Resumes the state of `to_state`. An invalid state raises `ValueError` and leaves the
        state as it was. With the configuration changed: pause of at most `cooldown_bars` candles
        (none if the pause is off, or if it is for drawdown and the drawdown is off), no
        «stop triggered» if the stop is off.
        """
        if not isinstance(state, dict) or state.get("version") != 1:
            raise ValueError(f"invalid protections state: an object with version 1 was expected, "
                                                          f"received {str(state)[:80]!r}")

        def number(name):
            v = state.get(name)
            if v is None:
                return None
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
                raise ValueError(f"invalid protections state: {name}={v!r}")
            return float(v)

        def flag(name):
            v = state.get(name, False)
            if not isinstance(v, bool):
                raise ValueError(f"invalid protections state: {name}={v!r}")
            return v

        def text(name):
            v = state.get(name)
            if v is not None and not isinstance(v, str):
                raise ValueError(f"invalid protections state: {name}={v!r}")
            return v

        day, hit = text("day"), state.get("daily_hit")
        if hit is not None and hit not in _DAILY_HITS:
            raise ValueError(f"invalid protections state: daily_hit={hit!r}")
        day_start = number("day_start_equity")
        reason = state.get("pause_reason")
        if reason is not None and reason not in _PAUSE_REASONS:
            raise ValueError(f"invalid protections state: pause_reason={reason!r}")
        left = state.get("pause_bars_left", 0)
        if isinstance(left, bool) or not isinstance(left, int) or left < 0:
            raise ValueError(f"invalid protections state: pause_bars_left={left!r}")
        values = dict(peak_equity=number("peak_equity"), entry_equity=number("entry_equity"),
                      last_equity=number("last_equity"), last_bar=text("last_bar"), last_note=text("last_note"),
                      stopped_out=flag("stopped_out"), was_long=flag("was_long"))
        # All valid: it applies.
        for k, v in values.items():
            setattr(self, k, v)
        self.pause_reason, self.pause_bars_left = reason, (left if reason is not None else 0)
        if self.cooldown_bars == 0 or (reason == "drawdown" and self.max_drawdown_pct == 0):
            self.pause_reason, self.pause_bars_left = None, 0
        self.pause_bars_left = min(self.pause_bars_left, self.cooldown_bars)
        if self.stop_loss_pct == 0:
            self.stopped_out = False
        # Day: only with a limit on (and the block only if that limit is still on).
        if self.daily_limits:
            self.day, self.day_start_equity = day, day_start
            self.daily_hit = hit if (hit == "loss" and self.daily_loss_pct > 0) or \
                (hit == "profit" and self.daily_profit_pct > 0) else None
        else:
            self.day = self.day_start_equity = self.daily_hit = None


# ----------------------------------------- Technical consensus filter
# RATING_FILTER: off (default, no download) | not_sell (BUY only if the 1d consensus is not
# «sell» or «strong sell») | buy (BUY only with «buy» or «strong buy»). It acts only on
# new BUYs: sales, stops and `review(None, …)` of /api/status pass without calling the provider.
# Consensus not available (error, fallback data, insufficient data) → no BUY (prudent rule).
# A denied BUY is a `RiskDecision(None, None, note)`: «skipped» with the note, never a block of the orders.
# The engine calls it outside the risk chain, last, only for a BUY that would really go out
# (after the candle quality block and the wait for the crossover): otherwise no download and
# no `signal["rating_filter"]`. In the note the balance has 3 decimals with the sign (−0.238; +0.095; 0.000):
# with at most 21 voters it is thus never confused with the ±0.1 and ±0.5 thresholds.
#
# `/api/status["rating_filter"]` (null with the filter off)::
#
#     {"mode": "not_sell" | "buy", "timeframe": "1d",
#      "last": {"label", "label_text", "score", "bar", "data_source", "checked_at"} | null,
#      "last_note": str | null,     # last note of a denied BUY
# "error": str | null}         # why the last consensus was not available (null if it was)
#
# `signal["rating_filter"]` (only in the cycles in which the filter evaluated a BUY)::
#
#     {"label", "score", "bar", "allowed": bool}
RATING_FILTER_MODES = ("off", "not_sell", "buy")
RATING_FILTER_TIMEFRAME = "1d"
RATING_FILTER_DENIED = "BUY not sent: 1d technical consensus “{label_text}” (balance {score}) with RATING_FILTER={mode}"
RATING_FILTER_UNAVAILABLE = ("BUY not sent: 1d technical consensus not available ({reason}) "
                                                          "with RATING_FILTER={mode}")
# Labels allowed for a BUY in each mode.
_RATING_ALLOWED = {"not_sell": ("strong_buy", "buy", "neutral"), "buy": ("strong_buy", "buy")}


def _score_text(score) -> str:
    """
    Balance with three decimals and sign: +0.095, −0.238, 0.000. With at most 21 voters three
    decimals never bring a balance onto the ±0.1 and ±0.5 thresholds (2/21 = 0.095 does not appear as +0.10).
    """
    if isinstance(score, bool) or not isinstance(score, (int, float)) or not math.isfinite(score):
        return "n.d."
    text = f"{abs(score):.3f}"
    if text == "0.000":
        return text
    return ("−" if score < 0 else "+") + text


class RatingFilter:
    """
    Filter on the daily technical consensus (RATING_FILTER). `provider()` returns the
    1d consensus (`{"label", "label_text", "score", "bar", "data_source", "checked_at", "reason"?}`)
    or raises if it is not available; it calls it only for a due BUY (target with weight > 0 and
    position known and ≤ 0). Every other case passes as it is without calling it: sales, bot
    stops, open position, `review(None, …)` of /api/status. A consensus without a label (insufficient
    data) or a provider error = not available = no BUY (prudent rule).
    A denied BUY is `RiskDecision(None, None, note)`: never `blocked`, so it does not count among the cycles
    with suspended orders. It has the shape of a `RiskManager`, but `TradingEngine` calls it outside the
    risk chain, last, only for a BUY that would really go out.

    `last_check` is the outcome of the last evaluation ({"label", "score", "bar", "allowed"}); the engine
    resets it before every cycle and puts it in `signal["rating_filter"]` if the filter evaluated.
    """

    timeframe = RATING_FILTER_TIMEFRAME

    def __init__(self, mode: str, provider: Callable[[], dict]) -> None:
        if mode not in _RATING_ALLOWED:
            raise ValueError(f"invalid consensus filter mode: {mode!r} (not_sell or buy expected)")
        self.mode = mode
        self.provider = provider
        self.last: dict | None = None
        self.last_note: str | None = None
        self.error: str | None = None
        self.last_check: dict | None = None

    def review(self, target: Target | None, context: RiskContext) -> RiskDecision:
        account = context.account
        position = account.position if account is not None else None
        if target is None or target.weight <= 0 or position is None or position > 0:
            return RiskDecision(target, None, None)
        try:
            rating = dict(self.provider())
        except Exception as exc:          # network, fallback data, bug: consensus not available
            rating, reason = None, f"{type(exc).__name__}: {str(exc)[:200]}"
        else:
            self.last = {k: rating.get(k) for k in ("label", "label_text", "score", "bar", "data_source",
                                                     "checked_at")}
            reason = None if rating.get("label") else (rating.get("reason") or rating.get("label_text")
                                                       or "consensus without a label")
        label = rating.get("label") if rating else None
        allowed = reason is None and label in _RATING_ALLOWED[self.mode]
        self.error = reason
        self.last_check = {"label": label, "score": rating.get("score") if rating else None,
                           "bar": rating.get("bar") if rating else None, "allowed": allowed}
        if allowed:
            return RiskDecision(target, None, None)
        if reason is not None:
            note = RATING_FILTER_UNAVAILABLE.format(reason=reason, mode=self.mode)
        else:
            note = RATING_FILTER_DENIED.format(label_text=rating.get("label_text") or label,
                                               score=_score_text(rating.get("score")), mode=self.mode)
        self.last_note = note
        return RiskDecision(None, None, note)

    def status(self) -> dict:
        """For `/api/status["rating_filter"]`."""
        return {"mode": self.mode, "timeframe": self.timeframe, "last": self.last, "last_note": self.last_note,
                "error": self.error}


# --------------------------------------------------------------- Execution
def _not_lower(now, before) -> bool:
    """`now` >= `before` for numbers; two None (broker without costs) count as equal."""
    if now is None and before is None:
        return True
    numbers = all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in (now, before))
    return numbers and now >= before


def parse_uncertain_symbols(raw) -> dict[str, dict]:
    """
    Symbols blocked by an uncertain outcome read from a saved state: a list of
    `{symbol, client_id, side, since}` (None or absent = none). `ValueError` with the field's name
    if the shape is wrong: never a silent restart with the block removed.
    """
    if raw is None:
        return {}
    if not isinstance(raw, list):
        raise ValueError(f"uncertain_symbols must be a list, found {type(raw).__name__}")
    out: dict[str, dict] = {}
    for i, item in enumerate(raw):
        if not isinstance(item, dict):
            raise ValueError(f"uncertain_symbols[{i}] must be an object")
        symbol, cid, side, since = (item.get(k) for k in ("symbol", "client_id", "side", "since"))
        if not (isinstance(symbol, str) and 1 <= len(symbol) <= 32):
            raise ValueError(f"uncertain_symbols[{i}].symbol must be a text of 1-32 characters")
        if not (isinstance(cid, str) and 1 <= len(cid) <= 128):
            raise ValueError(f"uncertain_symbols[{i}].client_id must be a text of 1-128 characters")
        if side not in ("BUY", "SELL"):
            raise ValueError(f"uncertain_symbols[{i}].side must be BUY or SELL")
        if since is not None and not isinstance(since, str):
            raise ValueError(f"uncertain_symbols[{i}].since must be a text or null")
        out[symbol] = {"client_id": cid, "side": side, "since": since}
    return out


CLIENT_ID_MAX = 128                      # maximum length accepted by the broker in the saved state


def make_client_id(bar, symbol: str, side: str, rule: str) -> str:
    """
    Fixed name of an order: `YYYYMMDD-HHMM-SYMBOL-side-rule`, with the UTC date and time of the
    closed candle that gave the signal (not the cycle's time). `bar` is an ISO 8601 text or a
    `datetime`/`pandas.Timestamp`; without a zone it already counts as UTC, with a zone it is converted. Pure and without pandas,
    so it gives the same text with pandas 2 and 3.
    """
    from datetime import datetime, timezone
    if isinstance(bar, str):
        text = bar.strip()
        bar = datetime.fromisoformat(text[:-1] + "+00:00" if text.endswith("Z") else text)
    if bar.tzinfo is not None:
        bar = bar.astimezone(timezone.utc)
    cid = f"{bar.strftime('%Y%m%d-%H%M')}-{symbol}-{str(side).lower()}-{rule}"
    if len(cid) > CLIENT_ID_MAX:        # beyond the limit the broker rejects the state at restart: tail replaced by a fingerprint
        digest = hashlib.sha256(cid.encode("utf-8")).hexdigest()[:8]
        cid = f"{cid[:CLIENT_ID_MAX - 9]}-{digest}"
    return cid


class Executor:
    """
    Sends the `OrderIntent`s to the broker with `place_order` (a rejection is a
    `rejected` order, not an exception) and remembers the last rejected BUY as
    (side, quantity, account cash, market price, the broker's fee_bps, slippage_bps):
    the same order with the same cash is not repeated at every cycle, unless
    the price or a cost has dropped (then it might become payable). A
    memory without a price or without costs (state saved earlier) makes the BUY be retried
    once. Sales do not touch this memory.
    """

    def __init__(self, broker: "BaseBroker") -> None:
        self.broker = broker
        self.last_rejection: tuple | None = None
        # Symbols with an order of uncertain outcome: {symbol: {client_id, side, since}}.
        # As long as there are any, `send` sends nothing on that symbol; they are removed by hand (`unblock`).
        self.uncertain_symbols: dict[str, dict] = {}

    def cash(self) -> float | None:
        """Account cash as in `get_account()` (rounded): it is the one in the rejection's key."""
        try:
            return float(self.broker.get_account()["cash"])
        except (NotImplementedError, KeyError):
            return None

    def rejection_key(self, intent: OrderIntent) -> tuple:
        """
        (side, quantity, account cash, market price, fee_bps, slippage_bps): a
        single account read, to be reused in `repeated` and `execute`. The costs are the
        broker's (None if it does not expose them).
        """
        return (intent.side, intent.quantity, self.cash(), intent.reference_price,
                getattr(self.broker, "fee_bps", None), getattr(self.broker, "slippage_bps", None))

    def repeated(self, intent: OrderIntent, key: tuple | None = None) -> str | None:
        """
        Reason for not sending `intent` (the same BUY already rejected with the same cash, at a
        price and with costs no higher than now), or None.
        """
        if intent.side == "BUY" and intent.quantity > 0:
            key = tuple(key if key is not None else self.rejection_key(intent))
            last = tuple(self.last_rejection or ())
            # Without price or costs (memory of an old state) it is not known whether it is payable now: it is retried.
            if len(key) >= 6 and len(last) >= 6 and key[:3] == last[:3] and all(
                    _not_lower(now, before) for now, before in zip(key[3:6], last[3:6])):
                return (f"BUY not repeated: {intent.quantity} {intent.symbol} already rejected by the broker "
                                                "with the same cash")
        return None

    def execute(self, intent: OrderIntent, *, key: tuple | None = None, timestamp: str | None = None,
                client_id: str | None = None) -> "Order":
        """
        Sends `intent`. For a BUY `key` is the rejection key already read (otherwise it is read).
        `client_id` goes to the broker only if there is one: without it, the call is the usual one.
        """
        if intent.side == "BUY" and key is None:
            key = self.rejection_key(intent)
        elif intent.side != "BUY":
            key = None
        extra = {} if client_id is None else {"client_id": client_id}
        order = self.broker.place_order(intent.symbol, intent.side, intent.quantity, intent.reference_price,
                                        timestamp=timestamp, **extra)
        self._finish(order, intent, key)
        return order

    def send(self, intent: OrderIntent, *, client_id: str, key: tuple | None = None,
             timestamp: str | None = None, since: str | None = None) -> "tuple[Order | None, str | None]":
        """
        Send with a fixed name. Returns `(order, None)` or `(None, reason)` without having
        sent anything: symbol blocked by an uncertain outcome, order already at the broker (log «order already sent»),
        or an unresolved uncertain outcome (symbol blocked, no second send). With an uncertain outcome the
        account and orders are reread: if the order is there, that one is used. `since` is the time written in the block.
        """
        from execution.broker import OrderAlreadySent, OrderOutcomeUnknown   # inside the function: the module stays pure
        symbol = intent.symbol
        blocked = self.uncertain_symbols.get(symbol)
        if blocked is not None:
            return None, (f"orders on {symbol} blocked: uncertain outcome of order {blocked.get('client_id')}; "
                                                    "unblock from the dashboard or with POST /api/bot/unblock")
        find = getattr(self.broker, "find_order", None)
        if find is not None and find(client_id) is not None:
            return None, self._already_sent(client_id)
        if intent.side == "BUY" and key is None:
            key = self.rejection_key(intent)
        try:
            return self.execute(intent, key=key, timestamp=timestamp, client_id=client_id), None
        except OrderAlreadySent:
            return None, self._already_sent(client_id)
        except OrderOutcomeUnknown:
            pass
        # Uncertain outcome: the account is reread, then the orders; never a second send.
        try:
            self.broker.get_account()
        except Exception:                      # noqa: BLE001 - the reread is an attempt, it must not stop the cycle
            logger.warning("uncertain outcome: re-reading the account failed (%s)", client_id, exc_info=True)
        try:
            order = find(client_id) if find is not None else None
        except Exception:                      # noqa: BLE001
            logger.warning("uncertain outcome: re-reading the orders failed (%s)", client_id, exc_info=True)
            order = None
        if order is not None:
            logger.warning("uncertain outcome resolved: order %s is at the broker (%s)", client_id, order.status)
            self._finish(order, intent, key)
            return order, None
        self.uncertain_symbols[symbol] = {"client_id": client_id, "side": intent.side, "since": since}
        logger.error("uncertain outcome of order %s and order not found: no new submission, %s blocked "
                                          "until you unblock it (POST /api/bot/unblock)", client_id, symbol)
        return None, (f"uncertain outcome of order {client_id}: order not found at the broker, {symbol} blocked "
                                            "until you unblock it (dashboard or POST /api/bot/unblock)")

    @staticmethod
    def _already_sent(client_id: str) -> str:
        logger.info("order already sent: %s", client_id)
        return f"order already sent: {client_id}"

    def _finish(self, order: "Order", intent: OrderIntent, key: tuple | None) -> None:
        if order.status != _REJECTED and intent.reason in _ORDER_REASONS \
                and getattr(order, "reason", None) is None:
            # Stop of the bot's protections and strategy exits (stop_loss, take_profit,
            # trailing_stop: bot and event-driven backtest): the reason stays on the executed order
            # (broker.json, archive, equity.csv). The signal's orders stay as always, without
            # reason; that of a rejection is not touched.
            order.reason = intent.reason
        if key is not None:
            self.last_rejection = key if order.status == _REJECTED else None


# ------------------------------------------------------- Strategy exits in the bot
BOT_EXIT_REASONS = ("stop_loss", "take_profit", "trailing_stop", "trailing_channel")
# Reasons that stay on the executed order (`Executor.execute`): protections and strategy exits.
_ORDER_REASONS = (RISK_STOP_REASON,) + RISK_DAILY_REASONS + BOT_EXIT_REASONS
# Sale of «Close everything and stop»; the reason stays on the executed order.
MANUAL_FLATTEN_REASON = "manual_flatten"
_ORDER_REASONS += (MANUAL_FLATTEN_REASON,)
EXIT_BOT_RULE = ("Strategy exits in the bot: from the closed candle after the purchase one, same rule as the "
                                  "backtest (gap at the open → at the open; stop and target in the same candle → stop; trailing from "
                                  "the high of the previous candles); sale at the level, like a stop order already at the broker.")
EXIT_REENTRY_TEXT = "BUY not sent: after the exit for {reason} it re-enters only when the signal returns to 0"
_EXIT_STATE_VERSION = 1


@dataclass(frozen=True)
class ExitHit:
    """Exit found: candle (ISO), reference price X (level or open) and reason."""

    bar: str
    price: float
    reason: str


@dataclass(frozen=True)
class ExitScan:
    """
    Result of `StrategyExits.scan`: exit (or None), trailing peak after the candles checked without an exit
    (None without a trade), last candle checked and ambiguous bars decided with the prudent rule.
    With the channel trailing also its level (`channel`).
    """

    hit: ExitHit | None
    peak: float | None
    checked_through: str | None
    prudent: int
    channel: float | None = None       # channel level after the candles checked (None if off or unknown)


def _naive_ts(value):
    """Pandas instant in UTC without a zone (like the index of the bot's data)."""
    import pandas as pd

    ts = pd.Timestamp(value)
    return ts.tz_convert("UTC").tz_localize(None) if ts.tzinfo is not None else ts


def _naive_index(index):
    """Date index in UTC without a zone (`ValueError` if they are not dates)."""
    import pandas as pd

    idx = pd.DatetimeIndex(index)
    return idx.tz_convert("UTC").tz_localize(None) if idx.tz is not None else idx


def _exit_words(reason: str | None) -> str:
    """Reason in words for the texts: stop loss, take profit, trailing stop."""
    return str(reason or "stop_loss").replace("_", " ")


class StrategyExits:
    """
    The strategy's stop loss, take profit and trailing stop in the bot (`EXIT_BOT_RULE`), with the same per-bar
    function of the backtest (`strategy.quant_model._bar_exit`) and the same opens/highs/lows (`exit_bars`): it is the
    `execution="close"` path of the event-driven backtest (`backtest/event_driven.py`).

    * Only the **closed** candles after the purchase one (`entry_bar`, the row of the BUY's price,
      which may be forming) and after `checked_through` are checked, in order, with the gap at the open and without a lens:
      a candle that touches both stop and target goes to the stop and is counted in `prudent_bars`.
    * Levels from the BUY's executed price; trailing peak = maximum of the entry price and of the highs of the
      candles already checked (a candle's high counts from the next candle).
    * After an exit `stopped` stays true until the signal goes back to 0 on real data (`signal_flat`).

    `scan` is pure; the state changes only with `commit` (no exit), `commit_exit` (exit executed), `flat`,
    `signal_flat`, `open_trade`, `rebuild` and `load_state`. The state (`to_state`, version 1) travels in the bot's
    signal (`last_signal["strategy_exit"]["state"]`): status.json of tools/bot_once.py and the SQLite archive.
    """

    def __init__(self, stop_loss_pct: float | None = None, take_profit_pct: float | None = None,
                 trailing_pct: float | None = None, trailing_channel_bars: int | None = None) -> None:
        from strategy.quant_model import check_channel_bars, check_exit_level

        self.stop_loss_pct = check_exit_level("stop_loss_pct", stop_loss_pct)
        self.take_profit_pct = check_exit_level("take_profit_pct", take_profit_pct)
        self.trailing_pct = check_exit_level("trailing_pct", trailing_pct)
        self.trailing_channel_bars = check_channel_bars(trailing_channel_bars)
        # Fractions as in the event-driven backtest (pct / 100): same levels to the bit.
        self._sl, self._tp, self._tr = (None if v is None else v / 100
                                        for v in (self.stop_loss_pct, self.take_profit_pct, self.trailing_pct))
        self.trade: dict | None = None
        self._stopped = False
        self.last_exit: dict | None = None
        self.prudent_bars = 0
        self.note: str | None = None

    @classmethod
    def from_params(cls, params) -> "StrategyExits | None":
        """Exits from the strategy's parameters, or None if they are all off (`exit_levels` empty)."""
        from strategy.quant_model import exit_levels

        levels = exit_levels(params)
        return cls(**levels) if levels else None

    @property
    def enabled(self) -> bool:
        return any(v is not None for v in (self._sl, self._tp, self._tr, self.trailing_channel_bars))

    @property
    def stopped(self) -> bool:
        return self._stopped

    # ------------------------------------------------------------ Trade
    def _levels(self, entry_price: float) -> tuple:
        stop = entry_price * (1 - self._sl) if self._sl is not None else None
        target = entry_price * (1 + self._tp) if self._tp is not None else None
        return stop, target

    def open_trade(self, *, entry_bar: str, entry_price: float, order_id: str) -> None:
        """BUY executed: levels from `entry_price`, check from the closed candle after `entry_bar`."""
        self.trade = {"entry_order_id": str(order_id), "entry_bar": str(entry_bar), "entry_price": float(entry_price),
                      "peak": float(entry_price), "checked_through": None, "rebuilt": False}
        if self.trailing_channel_bars is not None:
            self.trade["channel"] = None       # channel level: only with the channel on
        self.note = None

    def rebuild(self, *, entry_price: float, order_id: str, bars, entry_time: str | None = None) -> None:
        """
        State missing, unreadable or from another order with an open position: the check starts from the candle
        closed after the last of `bars` (never retroactive exits on old candles); peak = maximum of
        `entry_price` and of the highs of the `bars` candles started after the order time `entry_time` (only
        `entry_price` if unknown). `entry_bar` = last candle started not after the order (None if there is none).
        """
        import numpy as np

        entry_price = float(entry_price)
        index = _naive_index(bars.index)
        checked = index[-1].isoformat() if len(index) else None
        peak, entry_bar = entry_price, None
        when = None
        if entry_time is not None:
            try:
                when = _naive_ts(entry_time)
            except (TypeError, ValueError):
                when = None
        if when is not None and len(index):
            highs = bars["high"].to_numpy(dtype=float) if "high" in bars.columns else \
                bars["close"].to_numpy(dtype=float)
            cut = int(index.searchsorted(when, side="right"))     # candles started after the order: from `cut`
            if cut > 0:
                entry_bar = index[cut - 1].isoformat()
            vals = highs[cut:]
            vals = vals[np.isfinite(vals)]
            if len(vals):
                peak = max(peak, float(vals.max()))
        self.trade = {"entry_order_id": str(order_id), "entry_bar": entry_bar, "entry_price": entry_price,
                      "peak": peak, "checked_through": checked, "rebuilt": True}
        if self.trailing_channel_bars is not None:
            # Channel = maximum of the rolling lows of the candles started after the order (like the peak); None if
            # it is not known when the order was given: it restarts from the new candles.
            channel = None
            if when is not None and len(index):
                floors = self._channel_floor(bars)[cut:]
                floors = floors[np.isfinite(floors)]
                channel = float(floors.max()) if len(floors) else None
            self.trade["channel"] = channel
        self.note = (f"exit state rebuilt for order {order_id}: checking from the closed candle after "
                                          f"{checked}, trailing peak from the highs available after the purchase")

    def _channel_floor(self, bars):
        """Minimum of the previous `trailing_channel_bars` candles, for every candle of `bars` (NaN where there is none)."""
        import numpy as np

        from strategy.quant_model import channel_floor, exit_bars

        n = len(bars)

        def column(name):
            return bars[name].to_numpy(dtype=float) if name in bars.columns else np.full(n, np.nan)

        _, _, low = exit_bars(bars["close"].to_numpy(dtype=float),
                              bars["open"].to_numpy(dtype=float) if "open" in bars.columns else None,
                              column("high"), column("low"))
        return channel_floor(low, self.trailing_channel_bars)

    def scan(self, bars, skip=None) -> ExitScan:
        """
        Checks the closed candles `bars` (ascending index, columns close and, if present, open/high/low) after the
        purchase candle and after `checked_through`, stopping at the first exit. It does not change the state.
        `skip`: boolean mask like `bars` of the suspect candles to ignore: no exit on
        them and their high does not enter the trailing peak; the last checked candle advances all the same.
        """
        import numpy as np

        from strategy.quant_model import _bar_exit, exit_bars

        trade = self.trade
        if trade is None:
            return ExitScan(None, None, None, 0)
        peak, checked, prudent = float(trade["peak"]), trade["checked_through"], 0
        if not len(bars):
            return ExitScan(None, peak, checked, 0)
        marks = [trade[k] for k in ("entry_bar", "checked_through") if trade.get(k) is not None]
        index = _naive_index(bars.index)
        n = len(index)
        if not marks:
            # Neither a purchase candle nor candles already checked (state rebuilt without closed candles): it is not known
            # which candles come after the purchase, so no check; it restarts from the candle after the last
            # of `bars`. Never retroactive exits.
            return ExitScan(None, peak, index[-1].isoformat(), 0)
        after = max(_naive_ts(m) for m in marks)
        first = int(index.searchsorted(after, side="right"))

        def column(name):
            return bars[name].to_numpy(dtype=float) if name in bars.columns else np.full(n, np.nan)

        close = bars["close"].to_numpy(dtype=float)
        opens, high, low = exit_bars(close, bars["open"].to_numpy(dtype=float) if "open" in bars.columns else None,
                                     column("high"), column("low"))
        stop_fixed, target = self._levels(float(trade["entry_price"]))
        # Channel: minimum of the N previous closed candles, over all the candles of `bars`; the trade's
        # level rises and does not fall, as in the event-driven backtest's `protect`. Without a channel `chan` stays None.
        floor = channel = None
        if self.trailing_channel_bars is not None:
            floor = self._channel_floor(bars)
            channel = trade.get("channel")
        for i in range(first, n):
            if skip is not None and skip[i]:
                checked = index[i].isoformat()
                continue
            trail = peak * (1 - self._tr) if self._tr is not None else None
            if floor is not None and np.isfinite(floor[i]):
                channel = float(floor[i]) if channel is None else max(channel, float(floor[i]))
            hit, lens_state = _bar_exit(opens[i], high[i], low[i], stop_fixed, trail, target, gap=True, cap=False,
                                        lens_bar=None, peak=peak if self._tr is not None else None,
                                        channel=channel)
            if lens_state == "unresolved":
                prudent += 1
            checked = index[i].isoformat()
            if hit is not None:
                return ExitScan(ExitHit(checked, float(hit[0]), str(hit[1])), float(peak), checked, prudent, channel)
            peak = max(peak, float(high[i]))
        return ExitScan(None, float(peak), checked, prudent, channel)

    def commit(self, scan: ExitScan) -> None:
        """No exit: peak, last checked candle and prudent bars advance."""
        if self.trade is None or scan.hit is not None:
            return
        if scan.peak is not None:
            self.trade["peak"] = float(scan.peak)
        if self.trailing_channel_bars is not None and scan.channel is not None:
            self.trade["channel"] = float(scan.channel)
        self.trade["checked_through"] = scan.checked_through
        self.prudent_bars += int(scan.prudent)

    def commit_exit(self, scan: ExitScan, order) -> None:
        """Executed exit (`order`, the SELL): trade closed, `stopped` true, `last_exit` written."""
        hit = scan.hit
        self.prudent_bars += int(scan.prudent)
        self.last_exit = {"bar": hit.bar, "reason": hit.reason, "level_price": float(hit.price),
                          "fill_price": float(getattr(order, "price", hit.price)),
                          "order_id": getattr(order, "id", None), "at": getattr(order, "timestamp", None)}
        self.trade = None
        self._stopped = True
        self.note = None

    def flat(self) -> None:
        """Position at 0 for other reasons (signal, protections, by hand): trade closed, `stopped` unchanged."""
        self.trade = None

    def signal_flat(self) -> None:
        """Signal at 0 on real data: re-entry possible again."""
        self._stopped = False

    def reentry_text(self) -> str:
        return EXIT_REENTRY_TEXT.format(reason=_exit_words((self.last_exit or {}).get("reason")))

    # ------------------------------------------------------------ State
    def to_state(self) -> dict:
        return {"version": _EXIT_STATE_VERSION, "trade": dict(self.trade) if self.trade is not None else None,
                "stopped": self._stopped, "last_exit": dict(self.last_exit) if self.last_exit is not None else None,
                "prudent_bars": self.prudent_bars}

    def load_state(self, state: Any) -> None:
        """Resumes the state of `to_state`; an invalid state raises `ValueError` and changes nothing."""
        def bad(what):
            return ValueError(f"invalid strategy exits state: {what}")

        if not isinstance(state, dict) or state.get("version") != _EXIT_STATE_VERSION:
            raise bad(f"an object with version {_EXIT_STATE_VERSION} was expected, received {str(state)[:80]!r}")

        def number(obj, name, positive=False, optional=False):
            v = obj.get(name)
            if v is None and optional:
                return None
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or \
                    (positive and v <= 0):
                raise bad(f"{name}={v!r}")
            return float(v)

        def text(obj, name, optional=True):
            v = obj.get(name)
            if (v is None and optional) or isinstance(v, str):
                return v
            raise bad(f"{name}={v!r}")

        trade = state.get("trade")
        if trade is not None:
            if not isinstance(trade, dict):
                raise bad(f"trade={trade!r}")
            trade_raw = trade
            rebuilt = trade_raw.get("rebuilt", False)
            if not isinstance(rebuilt, bool):
                raise bad(f"rebuilt={rebuilt!r}")
            trade = {"entry_order_id": text(trade_raw, "entry_order_id", optional=False),
                     "entry_bar": text(trade_raw, "entry_bar"),
                     "entry_price": number(trade_raw, "entry_price", positive=True),
                     "peak": number(trade_raw, "peak", positive=True),
                     "checked_through": text(trade_raw, "checked_through"), "rebuilt": rebuilt}
            # Channel level, optional and in the same state version: absent (earlier state)
            # = to be recomputed from the new candles. With the channel on the key is always there (None if unknown).
            if "channel" in trade_raw or self.trailing_channel_bars is not None:
                trade["channel"] = number(trade_raw, "channel", positive=True, optional=True)
            for name in ("entry_bar", "checked_through"):
                if trade[name] is not None:
                    try:
                        _naive_ts(trade[name])
                    except (TypeError, ValueError) as exc:
                        raise bad(f"{name}={trade[name]!r}") from exc
        stopped = state.get("stopped", False)
        if not isinstance(stopped, bool):
            raise bad(f"stopped={stopped!r}")
        last = state.get("last_exit")
        if last is not None:
            if not isinstance(last, dict) or last.get("reason") not in BOT_EXIT_REASONS:
                raise bad(f"last_exit={str(last)[:80]!r}")
            last = {"bar": text(last, "bar"), "reason": last["reason"],
                    "level_price": number(last, "level_price", optional=True),
                    "fill_price": number(last, "fill_price", optional=True),
                    "order_id": text(last, "order_id"), "at": text(last, "at")}
        prudent = state.get("prudent_bars", 0)
        if isinstance(prudent, bool) or not isinstance(prudent, int) or prudent < 0:
            raise bad(f"prudent_bars={prudent!r}")
        self.trade, self._stopped, self.last_exit, self.prudent_bars = trade, stopped, last, prudent

    def status(self) -> dict:
        """For `/api/status["strategy_exits"]`: configuration, rule, trades and levels."""
        current = self.trade        # a single read: the cycle may close the trade in the meantime
        last = self.last_exit
        trade = None
        if current is not None:
            p_in = float(current["entry_price"])
            stop, target = self._levels(p_in)
            peak = float(current["peak"])
            trade = {"entry_order_id": current["entry_order_id"], "entry_bar": current["entry_bar"],
                     "entry_price": p_in, "stop_level": stop, "target_level": target,
                     "trailing_level": peak * (1 - self._tr) if self._tr is not None else None, "peak": peak,
                     "checked_through": current["checked_through"], "rebuilt": current["rebuilt"]}
            if self.trailing_channel_bars is not None:
                trade["channel_level"] = current.get("channel")      # only with the channel on
        out = {"stop_loss_pct": self.stop_loss_pct, "take_profit_pct": self.take_profit_pct,
               "trailing_pct": self.trailing_pct, "rule": EXIT_BOT_RULE, "trade": trade, "stopped": self._stopped,
               "last_exit": dict(last) if last is not None else None,
               "prudent_bars": self.prudent_bars, "note": self.note}
        if self.trailing_channel_bars is not None:
            out["trailing_channel_bars"] = self.trailing_channel_bars
        return out
