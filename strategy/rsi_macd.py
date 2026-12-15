# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""
strategy/rsi_macd.py
====================
Long-only strategy combining RSI, MACD histogram and stochastic with fuzzy rules.

Idea from the THESIS-fuzzylogic-stocks thesis (alessandroiva): three levels Low / Med /
High for each indicator with Gaussian memberships, rules with AND = minimum,
aggregation with the maximum, parameters suited to genetic optimization.
Code written from scratch (the repo has no license) and adapted to QTS:

* long only: the Sell rules close the position, they do not open shorts;
* the MACD histogram is normalized with the standard deviation of the last
  `norm_window` bars (the thesis uses the range of the whole series: look-ahead);
* removed the Buy rule with the same premise as a Sell rule
  (MACD Low ∧ RSI High ∧ STO High), which cancel each other in the thesis.

Rules (strength = minimum of the memberships):
    Buy  : MACD High ∧ RSI Low ∧ STO Low     |   MACD High ∧ RSI Med ∧ STO Med
    Sell : MACD Low ∧ RSI Med ∧ STO High     |   RSI High ∧ STO Low
           MACD Low ∧ RSI High ∧ STO High
It enters when Buy − Sell > threshold, exits when Sell − Buy > threshold,
otherwise it keeps the state. The signal of bar t uses only data up to t.

Without all three indicators valid (warm-up, or a NaN mid-series:
a missing `high` removes the stochastic for `sto_k + sto_smooth − 1` bars, a
window of flat prices makes the MACD z-score NaN) the state is kept: no
entries or signal exits while the indicator is missing, so a long position
stays open. The backtest's stops (`stop_loss_pct`, `take_profit_pct`,
`trailing_pct`) stay active. During the warm-up the state is 0, so no
long signal before `warmup_bars()` (`tests/test_warmup.py`).
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from strategy.indicators import macd_histogram, rsi, stochastic_k
from strategy.quant_model import (
    EXIT_LIMITS,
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

# Base width of the Gaussians, multiplied by `sigma`.
_RSI_WIDTH = 10.0
_STO_WIDTH = 15.0
_MACD_WIDTH = 0.75
_MACD_CENTERS = (-1.0, 0.0, 1.0)   # histogram in standard deviations


def gauss(x, center: float, width: float):
    """Gaussian membership: 1 at the center, exp(−½) at a distance of one width."""
    return np.exp(-0.5 * ((np.asarray(x, dtype=float) - center) / width) ** 2)


@dataclass
class RsiMacdParams:
    rsi_window: int = 14
    macd_fast: int = 12
    macd_slow: int = 26
    macd_signal: int = 9
    sto_k: int = 14
    sto_smooth: int = 3
    norm_window: int = 50
    rsi_low: float = 30.0
    rsi_med: float = 50.0
    rsi_high: float = 70.0
    sto_low: float = 20.0
    sto_med: float = 50.0
    sto_high: float = 80.0
    sigma: float = 1.0           # multiplies the width of all the Gaussians
    threshold: float = 0.1       # minimum margin between Buy and Sell strength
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
        for name in ("rsi_window", "macd_fast", "macd_slow", "macd_signal", "sto_k", "norm_window"):
            if int(getattr(self, name)) < 2:
                raise ValueError(f"{name} must be at least 2.")
        if self.sto_smooth < 1:
            raise ValueError("sto_smooth must be at least 1.")
        if self.macd_fast >= self.macd_slow:
            raise ValueError("macd_fast must be smaller than macd_slow.")
        for prefix in ("rsi", "sto"):
            lo, med, hi = (getattr(self, f"{prefix}_{k}") for k in ("low", "med", "high"))
            if not 0 <= lo < med < hi <= 100:
                raise ValueError(f"Required: 0 <= {prefix}_low < {prefix}_med < {prefix}_high <= 100.")
        if self.sigma <= 0:
            raise ValueError("sigma must be > 0.")
        if not 0 <= self.threshold < 1:
            raise ValueError("threshold must be in [0, 1).")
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


class RsiMacdFuzzy(BaseStrategy):
    """
    RSI + MACD + stochastic with fuzzy rules, long-only.

    Without valid indicators the state is kept (no entries or signal exits;
    the backtest's stops stay active): see the module docstring.
    """

    name = "rsi_macd_fuzzy"
    label = "RSI + MACD + stochastic (fuzzy rules)"
    description = ("Long-only: enters when the strength of the Buy rules (RSI, normalized MACD histogram and "
                                      "stochastic with Gaussian memberships) exceeds that of the Sell rules by more than the threshold, exits in the "
                                      "opposite case; without all indicators valid it keeps the state.")
    params_class = RsiMacdParams
    # Registry: specific fields in the dataclass's order. The constraints between fields
    # (macd_fast < macd_slow, low < med < high) stay in `RsiMacdParams.__post_init__`.
    param_specs = (
        ParamSpec("rsi_window", "RSI (candles)", "int", 2, 200),
        ParamSpec("macd_fast", "MACD fast", "int", 2, 200),
        ParamSpec("macd_slow", "MACD slow", "int", 2, 400),
        ParamSpec("macd_signal", "MACD signal", "int", 2, 200),
        ParamSpec("sto_k", "Stochastic %K (candles)", "int", 2, 200),
        ParamSpec("sto_smooth", "Stochastic smoothing", "int", 1, 50),
        ParamSpec("norm_window", "MACD normalization (candles)", "int", 2, 500),
        ParamSpec("rsi_low", "RSI low", "float", 0, 100),
        ParamSpec("rsi_med", "RSI middle", "float", 0, 100),
        ParamSpec("rsi_high", "RSI high", "float", 0, 100),
        ParamSpec("sto_low", "Stochastic low", "float", 0, 100),
        ParamSpec("sto_med", "Stochastic middle", "float", 0, 100),
        ParamSpec("sto_high", "Stochastic high", "float", 0, 100),
        ParamSpec("sigma", "Width of the Gaussians (σ)", "float", 0, 10, lo_open=True),
        ParamSpec("threshold", "Threshold between Buy and Sell", "float", 0, 1, hi_open=True),
    )
    # For `warmup_report`: the Buy/Sell strengths are 0 where an indicator is missing, they are not indicators.
    indicator_columns = ("rsi", "macd_z", "sto")

    def __init__(self, params: RsiMacdParams | None = None) -> None:
        super().__init__(params or RsiMacdParams())

    def warmup_bars(self) -> int:
        """
        Bars before all the indicators are defined: RSI from bar
        `rsi_window`, MACD z-score from `macd_slow − 1 + norm_window − 1`,
        stochastic from `sto_k − 1 + sto_smooth − 1`.
        """
        p = self.params
        return max(p.rsi_window, p.macd_slow + p.norm_window - 2, p.sto_k + p.sto_smooth - 2)

    def generate_signals(self, data: pd.DataFrame) -> pd.DataFrame:
        missing = [c for c in ("high", "low", "close") if c not in data.columns]
        if missing:
            raise ValueError(f"The DataFrame must contain the columns {missing}.")
        warm = self.warmup_bars()
        if len(data) < warm + 1:      # bar `warm` is the first with all the indicators defined
            raise InsufficientDataError(f"Insufficient data: need at least {warm + 1} bars, received {len(data)}.")
        p = self.params
        df = data.copy()

        df["rsi"] = rsi(df["close"], p.rsi_window)
        hist = macd_histogram(df["close"], p.macd_fast, p.macd_slow, p.macd_signal)
        scale = hist.rolling(p.norm_window, min_periods=p.norm_window).std()
        df["macd_z"] = hist / scale.where(scale > 0)
        df["sto"] = stochastic_k(df["high"], df["low"], df["close"], p.sto_k, p.sto_smooth)

        w = p.sigma
        r = {k: gauss(df["rsi"], c, _RSI_WIDTH * w) for k, c in zip("LMH", (p.rsi_low, p.rsi_med, p.rsi_high))}
        s = {k: gauss(df["sto"], c, _STO_WIDTH * w) for k, c in zip("LMH", (p.sto_low, p.sto_med, p.sto_high))}
        m = {k: gauss(df["macd_z"], c, _MACD_WIDTH * w) for k, c in zip("LMH", _MACD_CENTERS)}

        buy = np.maximum.reduce([
            np.minimum.reduce([m["H"], r["L"], s["L"]]),
            np.minimum.reduce([m["H"], r["M"], s["M"]]),
        ])
        sell = np.maximum.reduce([
            np.minimum.reduce([m["L"], r["M"], s["H"]]),
            np.minimum(r["H"], s["L"]),
            np.minimum.reduce([m["L"], r["H"], s["H"]]),
        ])
        valid = df[["rsi", "macd_z", "sto"]].notna().all(axis=1).to_numpy()
        buy = np.where(valid, buy, 0.0)
        sell = np.where(valid, sell, 0.0)
        df["buy_strength"] = buy
        df["sell_strength"] = sell

        # State: enters / exits only beyond the threshold, otherwise it stays as it was.
        signal = np.zeros(len(df), dtype=int)
        state = 0
        for i in range(len(df)):
            if valid[i]:
                if state == 0 and buy[i] - sell[i] > p.threshold:
                    state = 1
                elif state == 1 and sell[i] - buy[i] > p.threshold:
                    state = 0
            signal[i] = state
        df["signal"] = signal
        df["position"] = df["signal"].diff().fillna(0).astype(int)
        return df
