# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""
strategy/volatility_breakout.py
===============================
Long-only breakout after a volatility squeeze: tight Bollinger bands, then a close above the Donchian channel.

The idea comes from the public description of two Expert Advisors (squeeze of the bands, breakout of the
last bars' channel) and, for the relative squeeze, from a course on MQL5. The code is written from scratch
(no code copied) and adapted to QTS: long only, no pending orders, closed bars only.

Rules for the closed bar t (σ = population standard deviation of `bb_window` closes, `middle` = their mean):

* squeeze known at t−1, `squeeze_mode="absolute"`: the band width (upper − lower) / middle · 100 is at most
  `squeeze_pct` on every one of the `squeeze_bars` bars t−squeeze_bars … t−1;
* squeeze known at t−1, `squeeze_mode="relative"`: max σ of the `squeeze_recent` bars up to t−1 is at most
  (100 − `squeeze_drop_pct`)/100 · max σ of the `squeeze_ref` bars before them, and that reference is above 0;
* entry: squeeze and close above the highest high of the `channel` bars t−channel … t−1;
* exit: close below the middle band of bar t. Exit and entry on the same bar: flat.

Otherwise the state is kept. A comparison with a missing value is false: without squeeze or channel no
entry, without middle or close no exit (the state is kept; the backtest's stops stay active). The parameters
of the other mode are validated but have no effect. No signal before `warmup_bars()`.
"""

from __future__ import annotations

import math
import numbers
from dataclasses import dataclass

import numpy as np
import pandas as pd

from strategy.indicators import donchian, mean_sigma
from strategy.quant_model import (
    EXIT_LIMITS,
    STRATEGY_INT_TEXT,
    STRATEGY_NUMBER_TEXT,
    BaseStrategy,
    InsufficientDataError,
    ParamSpec,
    check_bps,
    check_channel_bars,
    check_execution,
    check_exit_level,
    check_position_size,
    check_rating_filter,
)

SQUEEZE_MODES = ("absolute", "relative")
# Specific parameters, in the order of the dataclass: shared by the class and `__post_init__`.
_SPECS = (
    ParamSpec("bb_window", "Bollinger bands (candles)", "int", 2, 200),
    ParamSpec("bb_k", "Band width (σ, absolute mode)", "float", 0, 10, lo_open=True),
    ParamSpec("squeeze_bars", "Squeeze length (candles, absolute mode)", "int", 1, 200),
    ParamSpec("squeeze_pct", "Maximum band width (%, absolute mode)", "float", 0, 100, lo_open=True),
    ParamSpec("channel", "Breakout channel (candles)", "int", 2, 200),
    ParamSpec("squeeze_mode", "Squeeze mode", "choice", choices=SQUEEZE_MODES),
    ParamSpec("squeeze_recent", "Recent volatility (candles, relative mode)", "int", 2, 100),
    ParamSpec("squeeze_ref", "Reference volatility (candles, relative mode)", "int", 2, 200),
    ParamSpec("squeeze_drop_pct", "Volatility drop (%, relative mode)", "float", 5, 95),
)


@dataclass
class VolatilityBreakoutParams:
    bb_window: int = 20
    bb_k: float = 2.0
    squeeze_bars: int = 20
    squeeze_pct: float = 5.0
    channel: int = 20
    squeeze_mode: str = "absolute"   # "absolute" (band width) or "relative" (drop of the deviation)
    squeeze_recent: int = 10
    squeeze_ref: int = 20
    squeeze_drop_pct: float = 60.0
    initial_capital: float = 10_000.0
    fee_bps: float = 5.0
    risk_free_rate: float = 0.0
    execution: str = "next_open"   # "next_open" (open of the bar after the signal) or "close"
    slippage_bps: float = 0.0      # slippage on the execution price, against you
    position_size_pct: float = 100.0   # share of the cash invested at every BUY
    stop_loss_pct: float | None = None     # protective exits of the backtest (None = off)
    take_profit_pct: float | None = None
    trailing_pct: float | None = None
    trailing_channel_bars: int | None = None   # channel trailing: minimum of the last N bars
    rating_filter: str = "off"   # 1d technical consensus filter on new BUYs

    def __post_init__(self) -> None:
        for spec in _SPECS:
            value = getattr(self, spec.name)
            if spec.kind == "int":
                whole = isinstance(value, numbers.Integral) or (
                    isinstance(value, numbers.Real) and math.isfinite(value) and value == int(value))
                if isinstance(value, bool) or not whole:
                    raise ValueError(STRATEGY_INT_TEXT.format(field=spec.name, raw=value))
                setattr(self, spec.name, spec.check(int(value)))
            elif spec.kind == "float":
                if isinstance(value, bool) or not isinstance(value, numbers.Real):
                    raise ValueError(STRATEGY_NUMBER_TEXT.format(field=spec.name))
                setattr(self, spec.name, float(spec.check(value)))     # NaN and infinity are out of the limits
            else:
                spec.check(value)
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


class VolatilityBreakout(BaseStrategy):
    """Breakout above the channel after a volatility squeeze, long-only: see the module docstring."""

    name = "volatility_breakout"
    label = "Breakout after a volatility squeeze"
    description = ("Long-only: after a volatility squeeze (tight Bollinger bands, or a deviation well below the "
                   "earlier one) it enters when the close breaks above the highest high of the previous candles, and "
                   "exits when the close falls below the middle band.")
    params_class = VolatilityBreakoutParams
    param_specs = _SPECS

    def __init__(self, params: VolatilityBreakoutParams | None = None) -> None:
        super().__init__(params or VolatilityBreakoutParams())

    def warmup_bars(self) -> int:
        """
        Index of the first bar that can have a signal; only the active mode counts. The minimum number of
        bars is one more.
        """
        p = self.params
        squeeze = p.squeeze_bars if p.squeeze_mode == "absolute" else p.squeeze_recent + p.squeeze_ref
        return max(p.bb_window + squeeze, p.channel)

    def generate_signals(self, data: pd.DataFrame) -> pd.DataFrame:
        missing = [c for c in ("high", "low", "close") if c not in data.columns]
        if missing:
            raise ValueError(f"The DataFrame must contain the columns {missing}.")
        warm = self.warmup_bars()
        if len(data) < warm + 1:
            raise InsufficientDataError(f"Insufficient data: need at least {warm + 1} bars, received {len(data)}.")
        p = self.params
        df = data.copy()
        n = len(df)
        bar = np.arange(n)

        close = df["close"].astype(float)
        middle, sigma = mean_sigma(close, p.bb_window)
        df["bb_middle"] = middle
        # `donchian` includes the current bar: the breakout compares with the channel of the previous ones.
        df["channel_high"] = donchian(df["high"], df["low"], p.channel)["upper"].shift(1)
        if p.squeeze_mode == "absolute":
            width = 2 * p.bb_k * sigma / middle.where(middle > 0) * 100
            widest = width.rolling(p.squeeze_bars, min_periods=p.squeeze_bars).max().shift(1)
            # The bar before the warm-up is already defined: blanked, so the first defined bar is `warmup_bars()`.
            df["squeeze_width"] = widest.where(bar >= p.bb_window + p.squeeze_bars)
            squeeze = df["squeeze_width"] <= p.squeeze_pct
        else:
            r, ref_bars = p.squeeze_recent, p.squeeze_ref
            df["sigma_recent"] = sigma.rolling(r, min_periods=r).max().shift(1)
            ref = sigma.rolling(ref_bars, min_periods=ref_bars).max().shift(1 + r)
            df["sigma_ref"] = ref.where(bar >= p.bb_window + r + ref_bars)
            # Reference above 0: on constant prices nothing has dropped.
            squeeze = (df["sigma_ref"] > 0) & (df["sigma_recent"] <= (100 - p.squeeze_drop_pct) / 100 * df["sigma_ref"])

        entry = (squeeze & (close > df["channel_high"])).to_numpy()
        leave = (close < middle).to_numpy()
        # State: that of the last bar with an entry or an exit (the exit wins), flat before the first one.
        last = np.maximum.accumulate(np.where(entry | leave, bar, -1))
        df["signal"] = ((last >= 0) & ~leave[last]).astype(int)
        df["position"] = df["signal"].diff().fillna(0).astype(int)
        return df
