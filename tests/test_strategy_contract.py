# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""
Contract of the strategies in `strategy/`.

`InsufficientDataError` (subclass of `ValueError`) when the data are too few: callers that
catch `ValueError` do not change, the bot can tell «insufficient data» from a real error.
"""

import pandas as pd
import pytest

from backtest.event_driven import signal_min_bars
from strategy.quant_model import (
    InsufficientDataError,
    MovingAverageCrossover,
    StrategyParams,
)
from strategy.rsi_macd import RsiMacdFuzzy, RsiMacdParams
from utils.data_fetcher import generate_mock_ohlcv


@pytest.fixture(scope="module")
def data() -> pd.DataFrame:
    return generate_mock_ohlcv("SPY", period="2y")


def test_insufficient_data_error_is_a_value_error():
    assert issubclass(InsufficientDataError, ValueError)


def test_moving_average_raises_insufficient_data(data):
    strat = MovingAverageCrossover(StrategyParams(short_window=5, long_window=20))
    with pytest.raises(InsufficientDataError, match=r"^Insufficient data: need at least 20 bars, received 19\.$"):
        strat.generate_signals(data.iloc[:19])


def test_rsi_macd_raises_insufficient_data(data):
    strat = RsiMacdFuzzy()
    with pytest.raises(InsufficientDataError, match=r"^Insufficient data: need at least \d+ bars, received 10\.$"):
        strat.generate_signals(data.iloc[:10])


# ---------------------------------------------- Warm-up and minimum number of bars
# For every strategy in strategy/ (discovered as in test_lookahead, plus RSI/MACD with short windows):
# signal_min_bars == warmup_bars() + 1: the strategy accepts the series that reaches the warm-up
# bar and rejects it with one bar fewer (InsufficientDataError);
# at bar warmup_bars() all the indicators are defined (at the bar before at least one is not) and the
# signal is 0 or 1, equal to the one computed on the whole series.
# If an indicator is NaN at the warm-up bar, warmup_bars() must be fixed, not the guard.
def _cases() -> dict:
    from tests.test_event_driven import STRATEGIES

    out = {}
    for name, make in STRATEGIES.items():
        out[name] = make
    out["MovingAverageCrossover_5_20"] = lambda: MovingAverageCrossover(StrategyParams(short_window=5,
                                                                                      long_window=20))
    out["RsiMacdFuzzy_rsi_long"] = lambda: RsiMacdFuzzy(RsiMacdParams(rsi_window=90))
    out["RsiMacdFuzzy_long_stochastic"] = lambda: RsiMacdFuzzy(RsiMacdParams(sto_k=80))   # the stochastic dominates
    return out


CASES = _cases()


def _indicators(strat, data: pd.DataFrame) -> list[str]:
    """Columns added by generate_signals, minus signal and position."""
    sig = strat.generate_signals(data)
    return [c for c in sig.columns if c not in data.columns and c not in ("signal", "position")]


@pytest.mark.parametrize("name", list(CASES))
def test_signal_min_bars_is_warmup_plus_one(name, data):
    strat = CASES[name]()
    w = strat.warmup_bars()
    assert signal_min_bars(strat, data, guess=w + 1) == w + 1
    assert signal_min_bars(strat, data, guess=1) == w + 1          # starting from below it finds the same minimum
    strat.generate_signals(data.iloc[: w + 1])
    with pytest.raises(InsufficientDataError):
        strat.generate_signals(data.iloc[:w])


@pytest.mark.parametrize("name", list(CASES))
def test_indicators_and_signal_are_defined_at_the_warmup_bar(name, data):
    strat = CASES[name]()
    w = strat.warmup_bars()
    cols = _indicators(strat, data)
    assert cols, "the strategy adds no indicators: the check would prove nothing"
    short = strat.generate_signals(data.iloc[: w + 1])
    assert short[cols].iloc[w].notna().all(), short[cols].iloc[w]
    full = strat.generate_signals(data)
    assert full[cols].iloc[w].notna().all()
    if w > 0:
        assert full[cols].iloc[w - 1].isna().any()                  # the warm-up bar is the first one
    assert int(short["signal"].iloc[w]) in (0, 1)
    assert int(short["signal"].iloc[w]) == int(full["signal"].iloc[w])


# ------------------------------------------------------- signal_min_bars
class _NeedsAtLeast(MovingAverageCrossover):
    """Accepts only series of at least `need` bars and counts the attempts (for signal_min_bars)."""

    name = "test_needs_at_least"

    def __init__(self, need: int) -> None:
        super().__init__(StrategyParams(short_window=1, long_window=2))
        self.need = need
        self.calls: list[int] = []

    def generate_signals(self, data: pd.DataFrame) -> pd.DataFrame:
        self.calls.append(len(data))
        if len(data) < self.need:
            raise InsufficientDataError(f"Insufficient data: need at least {self.need} bars, received {len(data)}.")
        return super().generate_signals(data)


def test_signal_min_bars_accepted_guess_is_returned_with_one_call(data):
    strat = _NeedsAtLeast(30)
    assert signal_min_bars(strat, data, guess=30) == 30 and strat.calls == [30]
    # Only upward: an accepted guess is returned as it is (the guess is a minimum, normally
    # warmup_bars() + 1, which the contract test verifies).
    strat = _NeedsAtLeast(30)
    assert signal_min_bars(strat, data, guess=40) == 40 and strat.calls == [40]


@pytest.mark.parametrize("need", [31, 32, 45, 100, 503, 504])
def test_signal_min_bars_searches_upwards_only(need, data):
    strat = _NeedsAtLeast(need)
    assert signal_min_bars(strat, data, guess=30) == need
    assert min(strat.calls) >= 30                                   # never below the guess
    assert len(strat.calls) <= 2 * 9 + 2                            # exponential jumps and binary search
