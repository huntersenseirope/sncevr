"""Automatic look-ahead check by truncating the data."""

import importlib
import inspect
import pkgutil

import numpy as np
import pandas as pd
import pytest

import strategy
from strategy import lookahead
from strategy.lookahead import assert_no_lookahead, check_lookahead, check_recursive, min_bars
from strategy.quant_model import BaseStrategy, MovingAverageCrossover, StrategyParams
from strategy.rsi_macd import RsiMacdFuzzy, RsiMacdParams
from strategy.volatility_breakout import VolatilityBreakout, VolatilityBreakoutParams
from utils.data_fetcher import generate_mock_ohlcv


@pytest.fixture
def data() -> pd.DataFrame:
    return generate_mock_ohlcv("FUZZY", period="2y")      # 504 bars, deterministic


# ------------------------------------------------------- Test strategies
# Each one has a different look-ahead if `future=True` and the correct version, which
# uses only the past, if `future=False`: the second serves as a control.
class _Fake(BaseStrategy):
    def __init__(self, future: bool = True) -> None:
        super().__init__(StrategyParams())
        self.future = future

    def _finish(self, df: pd.DataFrame, long: pd.Series) -> pd.DataFrame:
        df["signal"] = long.fillna(False).astype(int)
        df["position"] = df["signal"].diff().fillna(0).astype(int)
        return df

    def _causal(self, data: pd.DataFrame) -> pd.DataFrame:
        """Correct signal (close above yesterday's), for the strategies that go wrong elsewhere."""
        df = data.copy()
        return self._finish(df, df["close"] > df["close"].shift(1))


class ShiftMinusOne(_Fake):
    """Buys if TOMORROW's close is higher: `shift(-1)`."""

    name = "fake_shift_minus_one"

    def generate_signals(self, data: pd.DataFrame) -> pd.DataFrame:
        df = data.copy()
        df["other_close"] = df["close"].shift(-1 if self.future else 1)
        up = df["other_close"] > df["close"] if self.future else df["close"] > df["other_close"]
        return self._finish(df, up)


class CenteredMean(_Fake):
    """Centered moving average: half the window is in the future."""

    name = "fake_centered_mean"

    def generate_signals(self, data: pd.DataFrame) -> pd.DataFrame:
        df = data.copy()
        df["mean"] = df["close"].rolling(9, center=self.future, min_periods=9).mean()
        return self._finish(df, df["close"] > df["mean"])


class FullSeriesNormalisation(_Fake):
    """Z-score with the mean and standard deviation of the WHOLE series (as in the fuzzy thesis)."""

    name = "fake_full_series_normalisation"

    def generate_signals(self, data: pd.DataFrame) -> pd.DataFrame:
        df = data.copy()
        close = df["close"]
        if self.future:
            df["z"] = (close - close.mean()) / close.std()
        else:
            df["z"] = (close - close.expanding(2).mean()) / close.expanding(2).std()
        return self._finish(df, df["z"] > 0)


def _assert_caught(strat, data, column):
    """The check finds the look-ahead in the expected column and describes it in full."""
    found = check_lookahead(strat, data)
    assert found, "look-ahead not detected"
    assert {row["column"] for row in found} >= {column}
    for row in found:
        assert set(row) == {"t", "date", "column", "truncated", "full"}
        assert 0 <= row["t"] < len(data) - 1
        assert row["date"] == data.index[row["t"]]
        # The reported difference is true: recomputed here by hand.
        part = strat.generate_signals(data.iloc[: row["t"] + 1].copy())[row["column"]].iloc[-1]
        whole = strat.generate_signals(data.copy())[row["column"]].iloc[row["t"]]
        assert (pd.isna(part) and pd.isna(row["truncated"])) or part == row["truncated"]
        assert (pd.isna(whole) and pd.isna(row["full"])) or whole == row["full"]
        assert pd.isna(part) != pd.isna(whole) or part != whole
    with pytest.raises(AssertionError) as err:
        assert_no_lookahead(strat, data)
    assert strat.name in str(err.value) and column in str(err.value)
    # Control: the same strategy without future data passes.
    clean = type(strat)(future=False)
    assert check_lookahead(clean, data) == []
    assert_no_lookahead(clean, data)


# --------------------------------------------------------------- Look-ahead
def test_ma_crossover_passes(data):
    strat = MovingAverageCrossover(StrategyParams(short_window=20, long_window=50))
    assert check_lookahead(strat, data) == []
    assert check_lookahead(strat, data, samples=10, seed=5, columns=["signal", "sma_long"]) == []
    assert_no_lookahead(strat, data)


def test_rsi_macd_passes(data):
    strat = RsiMacdFuzzy(RsiMacdParams())
    # Also the indicator columns, not only the signal.
    assert {"rsi", "macd_z", "sto", "buy_strength", "sell_strength"} <= set(strat.generate_signals(data).columns)
    assert check_lookahead(strat, data) == []
    assert check_lookahead(strat, data, samples=20, seed=3) == []
    assert_no_lookahead(strat, data)


def _concrete_strategies() -> list:
    """Every concrete subclass of `BaseStrategy` defined in the `strategy` package."""
    for mod in pkgutil.iter_modules(strategy.__path__):
        importlib.import_module(f"strategy.{mod.name}")
    found, todo = [], [BaseStrategy]
    while todo:
        for sub in todo.pop().__subclasses__():
            todo.append(sub)
            if sub.__module__.startswith("strategy.") and not inspect.isabstract(sub) and sub not in found:
                found.append(sub)
    return sorted(found, key=lambda cls: cls.__name__)


def test_strategy_discovery_finds_the_known_ones():
    assert {MovingAverageCrossover, RsiMacdFuzzy} <= set(_concrete_strategies())


@pytest.mark.parametrize("cls", _concrete_strategies(), ids=lambda cls: cls.__name__)
def test_every_strategy_has_no_lookahead(cls, data):
    # Mandatory test: a new strategy in `strategy/` enters here by itself,
    # with the default parameters and on all the useful bars.
    before = data.copy()
    assert_no_lookahead(cls(), data, samples=len(data))
    pd.testing.assert_frame_equal(data, before)


def test_shift_minus_one_is_caught(data):
    _assert_caught(ShiftMinusOne(), data, "other_close")
    # It can also be seen by looking at the signal alone (also accepted as a single string).
    only_signal = check_lookahead(ShiftMinusOne(), data, columns=["signal"])
    assert only_signal and {row["column"] for row in only_signal} == {"signal"}
    assert repr(check_lookahead(ShiftMinusOne(), data, columns="signal")) == repr(only_signal)


def test_centered_mean_is_caught(data):
    _assert_caught(CenteredMean(), data, "mean")


def test_full_series_normalisation_is_caught(data):
    _assert_caught(FullSeriesNormalisation(), data, "z")


# ---------------------------------------- Strategies that touch the received data
class InPlacePeek(_Fake):
    """Adds `peek = close.shift(-1)` directly to the DataFrame received."""

    name = "fake_in_place_peek"

    def __init__(self, only_if_missing: bool = False) -> None:
        super().__init__()
        self.only_if_missing = only_if_missing

    def generate_signals(self, data: pd.DataFrame) -> pd.DataFrame:
        if not (self.only_if_missing and "peek" in data.columns):
            data["peek"] = data["close"].shift(-1)
        return self._finish(data, data["peek"] > data["close"])


@pytest.mark.parametrize("only_if_missing", [False, True])
def test_in_place_mutation_is_caught_and_caller_data_untouched(data, only_if_missing):
    before = data.copy()
    strat = InPlacePeek(only_if_missing)
    found = check_lookahead(strat, data)
    assert {"peek", "signal"} <= {row["column"] for row in found}
    with pytest.raises(AssertionError):
        assert_no_lookahead(strat, data)
    check_recursive(strat, data)
    min_bars(strat, data)
    # The strategy worked on copies: the caller's data are those from before.
    assert list(data.columns) == list(before.columns)
    pd.testing.assert_frame_equal(data, before)


class OverwriteClose(_Fake):
    """Overwrites an input column with its future value."""

    name = "fake_overwrite_close"

    def generate_signals(self, data: pd.DataFrame) -> pd.DataFrame:
        df = self._causal(data)
        df["close"] = df["close"].shift(-1).fillna(df["close"])
        return df


class ScaleVolume(_Fake):
    """Normalizes the volume with the maximum of the whole series."""

    name = "fake_scale_volume"

    def generate_signals(self, data: pd.DataFrame) -> pd.DataFrame:
        df = self._causal(data)
        df["volume"] /= df["volume"].max()
        return df


@pytest.mark.parametrize("cls, column", [(OverwriteClose, "close"), (ScaleVolume, "volume")])
def test_overwritten_input_column_is_caught(data, cls, column):
    found = check_lookahead(cls(), data)
    assert found and {row["column"] for row in found} == {column}
    with pytest.raises(AssertionError, match=column):
        assert_no_lookahead(cls(), data)


class InfiniteFlag(_Fake):
    """The future datum appears as infinity: it must not pass for «equal»."""

    name = "fake_infinite_flag"

    def generate_signals(self, data: pd.DataFrame) -> pd.DataFrame:
        df = self._causal(data)
        df["flag"] = np.where(df["close"].shift(-1) > df["close"], np.inf, 1.0)
        return df


def test_infinities_are_compared_exactly(data):
    same = lookahead._same
    inf = float("inf")
    assert same(inf, inf, 1e-9, 1e-12) and same(-inf, -inf, 1e-9, 1e-12)
    assert not same(5.0, inf, 1e-9, 1e-12)
    assert not same(inf, 5.0, 1e-9, 1e-12)
    assert not same(-inf, inf, 1e-9, 1e-12)
    assert not same(inf, -inf, 1e-9, 1e-12)
    assert not same(np.float64(1e300), np.float64(np.inf), 0.5, 1.0)
    assert not same(inf, float("nan"), 1e-9, 1e-12)
    found = check_lookahead(InfiniteFlag(), data)
    assert found and {row["column"] for row in found} == {"flag"}
    assert all(row["truncated"] == 1.0 and row["full"] == inf for row in found)
    # The tail does not depend on the history: no difference between different histories.
    assert check_recursive(InfiniteFlag(), data) == []


class OnlyPositionWrong(_Fake):
    """`signal` is correct, `position` anticipates tomorrow's change."""

    name = "fake_only_position_wrong"

    def generate_signals(self, data: pd.DataFrame) -> pd.DataFrame:
        df = self._causal(data)
        df["position"] = (df["signal"].shift(-1) - df["signal"]).fillna(0).astype(int)
        return df


def test_position_alone_is_checked(data):
    found = check_lookahead(OnlyPositionWrong(), data)
    assert found and {row["column"] for row in found} == {"position"}


class PeekFromDate(_Fake):
    """Look-ahead only from the bars with date >= `start` (and, if given, <= `end`)."""

    name = "fake_peek_from_date"

    def __init__(self, start, end=None, min_len: int = 1) -> None:
        super().__init__()
        self.start, self.end, self.min_len = start, end, min_len

    def generate_signals(self, data: pd.DataFrame) -> pd.DataFrame:
        if len(data) < self.min_len:
            raise ValueError(f"Insufficient data: need at least {self.min_len} bars.")
        df = self._causal(data)
        late = df.index >= self.start
        if self.end is not None:
            late &= df.index <= self.end
        df["peek"] = df["close"].shift(-1).where(late, df["close"])
        return df


def test_every_bar_is_checked_up_to_the_second_last(data):
    n = len(data)
    # Look-ahead only in the last 10 bars: with samples=len(data) all are found
    # except the last, where truncated and complete coincide by construction.
    tail_only = check_lookahead(PeekFromDate(data.index[n - 10]), data, samples=n)
    assert {row["t"] for row in tail_only} == set(range(n - 10, n - 1))
    # Look-ahead everywhere: all the bars from 0 to the second to last.
    everywhere = check_lookahead(ShiftMinusOne(), data, samples=n, columns=["other_close"])
    assert [row["t"] for row in everywhere] == list(range(n - 1))
    # samples greater than the available bars is not an error.
    assert len(check_lookahead(ShiftMinusOne(), data.head(60), samples=1000, columns=["other_close"])) == 59


def test_first_checked_bar_is_the_first_the_strategy_accepts(data):
    # The strategy rejects fewer than 30 bars and looks ahead only on bar 29,
    # the first computable: with samples=1 exactly that one is checked.
    strat = PeekFromDate(data.index[29], end=data.index[29], min_len=30)
    assert min_bars(strat, data) == 30
    found = check_lookahead(strat, data, samples=1)
    assert [(row["t"], row["column"]) for row in found] == [(29, "peek")]
    # The t start from the first bar for which the strategy does not raise ValueError.
    ma = MovingAverageCrossover(StrategyParams(short_window=20, long_window=50))
    assert min_bars(ma, data) == 50
    assert min_bars(RsiMacdFuzzy(), data) == RsiMacdFuzzy().warmup_bars() + 1
    with pytest.raises(ValueError):
        check_lookahead(ma, data.head(50))                           # no bar to compare
    with pytest.raises(ValueError):
        check_lookahead(ma, data.head(49))                           # the strategy rejects the series
    with pytest.raises(ValueError):
        check_lookahead(ma, data, columns=["does_not_exist"])
    with pytest.raises(ValueError):
        check_lookahead(ma, data, samples=0)


def test_sample_is_reproducible(data):
    strat = ShiftMinusOne()
    a = check_lookahead(strat, data, samples=10, seed=1)
    b = check_lookahead(strat, data, samples=10, seed=1)
    assert repr(a) == repr(b)                                        # repr: NaN is not equal to itself
    assert len({row["t"] for row in a}) == 10                        # shift(-1) is wrong at every bar
    assert {row["t"] for row in a} != {row["t"] for row in check_lookahead(strat, data, samples=10, seed=2)}
    # Defaults: 50 bars, seed 0.
    default = check_lookahead(strat, data, columns=["other_close"])
    assert len(default) == 50
    assert repr(default) == repr(check_lookahead(strat, data, samples=50, seed=0, columns=["other_close"]))


class LengthNoise(_Fake):
    """Columns that depend (very slightly) on the series length: noise, not look-ahead."""

    name = "fake_length_noise"

    def __init__(self, rel: float = 0.0, abs_: float = 0.0) -> None:
        super().__init__()
        self.rel, self.abs = rel, abs_

    def generate_signals(self, data: pd.DataFrame) -> pd.DataFrame:
        df = self._causal(data)
        df["noisy"] = df["close"] * (1 + self.rel * len(df))        # relative error <= rel * len
        df["tiny"] = self.abs * len(df)                              # close to zero: absolute error <= abs * len
        df["always_nan"] = np.nan
        return df


def test_default_tolerances_are_fixed(data):
    assert len(data) == 504
    # Declared defaults.
    look = inspect.signature(check_lookahead).parameters
    rec = inspect.signature(check_recursive).parameters
    assert (look["samples"].default, look["seed"].default) == (50, 0)
    assert (look["rtol"].default, look["atol"].default) == (1e-9, 1e-12)
    assert (rec["tail"].default, rec["rtol"].default, rec["atol"].default) == (50, 1e-6, 1e-12)
    # And really used. Bar 0, always in the sample, is the worst: between 1 and 504 bars
    # the relative error is rel * 503. With 1e-12 it is 5e-10 and passes, with 2e-11 it is 1e-8 and does not.
    # NaN = NaN.
    assert check_lookahead(LengthNoise(rel=1e-12), data) == []
    over = check_lookahead(LengthNoise(rel=2e-11), data)
    assert over and {row["column"] for row in over} == {"noisy"}
    # Absolute: 1e-15 * 504 = 5e-13 passes, 1e-13 * 504 = 5e-11 does not (the relative one does not help here).
    assert check_lookahead(LengthNoise(abs_=1e-15), data) == []
    over = check_lookahead(LengthNoise(abs_=1e-13), data)
    assert over and {row["column"] for row in over} == {"tiny"}
    # Tighter explicit tolerances also find the noise allowed before.
    strict = check_lookahead(LengthNoise(rel=1e-12), data, rtol=1e-13, atol=0.0)
    assert strict and {row["column"] for row in strict} == {"noisy"}


class Notes(_Fake):
    """Text column with legitimate `None`; `late` exists only with at least `late_from` bars."""

    name = "fake_notes"

    def __init__(self, late_from: int | None = None) -> None:
        super().__init__()
        self.late_from = late_from

    def generate_signals(self, data: pd.DataFrame) -> pd.DataFrame:
        df = self._causal(data)
        df["note"] = pd.Series([("long" if s else None) for s in df["signal"]], index=df.index, dtype=object)
        df["empty"] = pd.Series([None] * len(df), index=df.index, dtype=object)
        if self.late_from is not None and len(df) >= self.late_from:
            df["late"] = 1.0
        return df


def test_none_values_are_not_missing_columns(data):
    # `None` in an object column is a value like NaN, not a missing column.
    out = Notes().generate_signals(data)
    assert out["note"].isna().any() and out["note"].notna().any()
    assert check_lookahead(Notes(), data) == []
    assert check_recursive(Notes(), data) == []


def test_column_missing_on_truncated_data_is_reported(data):
    short = data.head(80)
    found = check_lookahead(Notes(late_from=40), short, samples=len(short))
    assert {row["column"] for row in found} == {"late"}
    assert {row["t"] for row in found} == set(range(0, 39))          # with t >= 39 the column is there
    assert all(row["truncated"] is lookahead._MISSING and row["full"] == 1.0 for row in found)
    with pytest.raises(AssertionError, match="missing column"):
        assert_no_lookahead(Notes(late_from=300), data)
    # The same between histories of different lengths.
    rec = check_recursive(Notes(late_from=300), data, lengths=(150, 400))
    assert [(row["length"], row["column"], row["n_diff"]) for row in rec] == [(150, "late", 50)]
    assert rec[0]["short"] is lookahead._MISSING and rec[0]["full"] == 1.0


class Breaks(_Fake):
    """Raises an error that is not `ValueError` at a precise length."""

    name = "fake_breaks"

    def __init__(self, at: int) -> None:
        super().__init__()
        self.at = at

    def generate_signals(self, data: pd.DataFrame) -> pd.DataFrame:
        if len(data) == self.at:
            raise ZeroDivisionError("division by zero in the indicator")
        return self._causal(data)


def test_other_exceptions_name_the_bar(data):
    with pytest.raises(RuntimeError, match=r"fake_breaks.*t=200\b.*ZeroDivisionError") as err:
        check_lookahead(Breaks(at=201), data, samples=len(data))
    assert isinstance(err.value.__cause__, ZeroDivisionError)
    with pytest.raises(RuntimeError, match=r"first 126 bars.*ZeroDivisionError"):
        min_bars(Breaks(at=126), data)                         # 126: a length that the binary search tries
    with pytest.raises(RuntimeError, match=r"150 bars.*ZeroDivisionError"):
        check_recursive(Breaks(at=150), data)


# ---------------------------------------------- Dependence on the history
def test_recursive_ma_stable(data):
    # The SMAs are finite windows: with at least long_window bars before the tail
    # the result does not depend on where the history begins.
    strat = MovingAverageCrossover(StrategyParams(short_window=20, long_window=50))
    assert check_recursive(strat, data) == []
    assert check_recursive(strat, data, lengths=(100, 150, 250, 400), tail=50, rtol=1e-12) == []
    # With fewer than long_window bars before the tail the SMAs are missing: it must be reported.
    short = check_recursive(strat, data, lengths=(80,), tail=50)
    assert {row["column"] for row in short} >= {"sma_long"}
    assert all(row["length"] == 80 and row["n_diff"] > 0 for row in short)


class SingleEma(_Fake):
    """A single recursive EMA, starting from the first close of the history."""

    name = "fake_single_ema"

    def __init__(self, alpha: float) -> None:
        super().__init__()
        self.alpha = alpha

    def generate_signals(self, data: pd.DataFrame) -> pd.DataFrame:
        df = self._causal(data)
        df["ema"] = df["close"].ewm(alpha=self.alpha, adjust=False).mean()
        return df


@pytest.mark.parametrize("alpha, length", [(0.05, 100), (0.05, 200), (0.1, 150), (2 / 27, 250)])
def test_recursive_measures_the_analytic_ema_error(data, alpha, length):
    # EMA(t) = α·close(t) + (1−α)·EMA(t−1), with EMA = close on the first bar.
    # Starting L bars before the end, the initial error e0 = close − full EMA
    # on that bar shrinks by (1−α) at every step: at the first bar of the tail
    # (L − tail steps later) it is exactly |e0|·(1−α)^(L−tail), then it keeps falling.
    tail, n = 50, len(data)
    strat = SingleEma(alpha)
    assert check_lookahead(strat, data) == []                        # recursive but does not look ahead
    full = strat.generate_signals(data)
    e0 = abs(data["close"].iloc[n - length] - full["ema"].iloc[n - length])
    expected = e0 * (1 - alpha) ** (length - tail)
    rows = check_recursive(strat, data, lengths=(length,), tail=tail, rtol=1e-12, atol=0.0)
    assert [row["column"] for row in rows] == ["ema"]
    row = rows[0]
    assert set(row) == {"length", "column", "n_diff", "max_abs_diff", "max_rel_diff", "date", "short", "full"}
    assert row["length"] == length and row["n_diff"] == tail
    assert row["max_abs_diff"] == pytest.approx(expected, rel=1e-6)
    assert row["date"] == data.index[n - tail]                       # the first bar of the tail is the worst
    assert abs(row["short"] - row["full"]) == pytest.approx(expected, rel=1e-6)
    assert row["full"] == full["ema"].iloc[n - tail]
    assert row["max_rel_diff"] >= row["max_abs_diff"] / full["ema"].iloc[-tail:].max()
    # The tolerance decides: just above the limit there is nothing to report, below there is.
    worst_rel = row["max_rel_diff"]
    assert check_recursive(strat, data, lengths=(length,), tail=tail, rtol=worst_rel * 1.01, atol=0.0) == []
    assert check_recursive(strat, data, lengths=(length,), tail=tail, rtol=worst_rel * 0.5, atol=0.0)


def test_recursive_fast_ema_forgets_its_start(data):
    # α = 0.5: after 100 bars the error is e0·2^−100, below any tolerance.
    assert check_recursive(SingleEma(0.5), data, lengths=(150,)) == []


@pytest.mark.parametrize("symbol", ["FUZZY", "TEST", "SPY", "AAPL", "BTC-USD", "ENI.MI"])
def test_recursive_rsi_macd_indicators_within_tolerance(symbol):
    """
    Known limit of RsiMacdFuzzy: the indicators depend on the start of the history.

    Wilder's RSI and MACD are exponential averages: they remember the first bar and
    forget it geometrically. The test fixes only what holds for every
    series; the numbers below are measurements, and change with the series.

    Maximum difference on the 50-bar tail compared with the whole series, with the
    default parameters. FUZZY mock series (504 bars), absolute (relative):

        history   rsi (points)       macd_z (std. dev.)    buy/sell_strength
        150       0.073 (1.3e-3)     0.013 (0.27)          0.0028 (4.9e-2)
        250       under 1e-6 rel.    3.5e-6 (7.3e-5)       7.5e-7 (1.3e-5)
        400       no difference beyond rtol = 1e-6 on all the columns

    On 16 mock series (2 years): at 150 bars rsi between 0.003 and 0.10 points and macd_z
    between 1.2e-4 and 0.014; at 250 bars macd_z up to 2.1e-5 and rsi within 1e-6 in 15
    cases out of 16 (1.2e-4 in the other); at 400 bars no difference in any.

    The stochastic is a finite window and does not depend on the history. The signal
    is stateful (it stays as it was between one threshold and the other): in the 16 series it coincides
    from 150 bars up; with 100 bars (26 useful before the tail, after the
    warm-up of 74) it differs in 13 series out of 16, for example in 25 bars
    out of 50 on FUZZY. Rule of thumb drawn from these measurements: at least 250 bars
    of history, 400 to reproduce the backtest within 1e-6. It holds for the mock series
    and the default parameters, it is not a guarantee.
    """
    data = generate_mock_ohlcv(symbol, period="2y")
    strat = RsiMacdFuzzy(RsiMacdParams())
    by = {(row["length"], row["column"]): row
          for row in check_recursive(strat, data, lengths=(100, 150, 250, 400))}

    # 400 bars: everything within the default tolerance (rtol = 1e-6).
    assert not [key for key in by if key[0] == 400]
    # The stochastic and the input data never appear.
    assert not [key for key in by if key[1] in {"sto", "open", "high", "low", "close", "volume"}]
    # 150 bars: the dependence is there and is reported, not hidden by the tolerance.
    for col in ("rsi", "macd_z"):
        assert by[150, col]["n_diff"] > 0
        assert 0 < by[150, col]["max_abs_diff"] < np.inf
        # With more history the difference falls (0 = no longer reported).
        longer = by.get((250, col), {"max_abs_diff": 0.0})["max_abs_diff"]
        assert longer < by[150, col]["max_abs_diff"]
    # 100 bars: the tail begins inside the warm-up, macd_z is missing on one side.
    assert by[100, "macd_z"]["n_diff"] == 50
    assert np.isinf(by[100, "macd_z"]["max_abs_diff"])
    if symbol == "FUZZY":
        # The stateful signal really changes (measured: 25 bars out of 50). It does not hold for
        # every series: if in the missing stretch the strategy was flat anyway, it coincides.
        assert by[100, "signal"]["n_diff"] > 0


def test_recursive_rejects_unusable_lengths(data):
    strat = MovingAverageCrossover()
    with pytest.raises(ValueError):
        check_recursive(strat, data, lengths=(len(data), 5000))      # none shorter than the series
    with pytest.raises(ValueError):
        check_recursive(strat, data, lengths=(30,), tail=50)         # shorter than the tail
    with pytest.raises(ValueError):
        check_recursive(strat, data, lengths=(60,), tail=50, columns=["does_not_exist"])
    with pytest.raises(ValueError):
        check_recursive(strat, data, tail=0)
    # Lengths not smaller than the series are skipped, the others are used.
    rows = check_recursive(SingleEma(0.05), data, lengths=(100, len(data), 9999), rtol=1e-12, columns="ema")
    assert [row["length"] for row in rows] == [100]


# ------------------------------- Series cuts with stop, target and trailing active (A1)
# For every strategy in strategy/ (the STRATEGIES of test_event_driven) and both engines: the backtest
# on data[:t+1] is the beginning of the one on the whole series, even with the protective exits. The cuts fall
# around every protective exit (bar before, same bar, bar after) and at a few fixed points.
# With `close` a signal order at the close of the cut's last bar is pending (`pending_order`),
# not executed: it is compared without; the protective exits of that bar are there in both.
STOP_LEVELS = {"stop_loss_pct": 1.5, "take_profit_pct": 3.0, "trailing_pct": 2.0}
PROTECTIVE = {"stop_loss", "take_profit", "trailing_stop"}


def _stop_strategies() -> dict:
    """
    Like STRATEGIES of test_event_driven (every strategy in strategy/ plus tuned RSI/MACD), built here:
    importing them from there at module level would make a circular import (test_event_driven imports this file).
    `test_stop_strategies_match_event_driven` checks that they are the same.
    """
    from dataclasses import replace

    out = {cls.__name__: (lambda cls=cls, **kw: cls(replace(cls().params, **kw))) for cls in _concrete_strategies()}
    tuned = RsiMacdParams(rsi_window=7, macd_fast=5, macd_slow=13, macd_signal=5, sto_k=9, sto_smooth=2,
                          norm_window=20, sigma=1.3, threshold=0.05)
    out["RsiMacdFuzzy_tuned"] = lambda **kw: RsiMacdFuzzy(replace(tuned, **kw))
    # With its defaults the breakout never trades on the daily mock series of these tests: a wider squeeze, and the
    # relative mode.
    breakout = VolatilityBreakoutParams(squeeze_pct=20)
    out["VolatilityBreakout"] = lambda **kw: VolatilityBreakout(replace(breakout, **kw))
    relative = VolatilityBreakoutParams(squeeze_mode="relative", bb_window=10, squeeze_recent=5, squeeze_ref=10,
                                        squeeze_drop_pct=20)
    out["VolatilityBreakout_relative"] = lambda **kw: VolatilityBreakout(replace(relative, **kw))
    return out


def test_stop_strategies_match_event_driven():
    from tests.test_event_driven import STRATEGIES

    mine = _stop_strategies()
    assert list(mine) == list(STRATEGIES)
    for name, make in mine.items():
        assert make(fee_bps=7).params == STRATEGIES[name](fee_bps=7).params, name


def _cuts(data: pd.DataFrame, trades: pd.DataFrame, t0: int) -> list[int]:
    n = len(data)
    exits = [data.index.get_loc(d) for d in trades.index[trades["reason"].isin(PROTECTIVE)]]
    near = {b + k for b in exits for k in (-1, 0, 1)}
    return sorted(t for t in near | {t0 + 1, t0 + 2, (t0 + n) // 2, n - 2} if t0 + 1 <= t <= n - 2)


def _expected_cut(full: pd.DataFrame, last, execution: str) -> pd.DataFrame:
    if execution == "next_open":
        return full[full.index <= last]
    return full[(full.index < last) | ((full.index == last) & full["reason"].isin(PROTECTIVE))]


@pytest.mark.parametrize("execution", ["next_open", "close"])
@pytest.mark.parametrize("name", list(_stop_strategies()))
def test_stops_prefix_invariant_vectorized(name, execution, data):
    strat = _stop_strategies()[name](fee_bps=5, slippage_bps=2, execution=execution, **STOP_LEVELS)
    full = strat.backtest(data)
    fired = set(full.trades["reason"]) & PROTECTIVE
    assert len(fired) >= 2, fired                       # the protective exits really fire
    t0 = full.metrics["warmup_bars"]
    for t in _cuts(data, full.trades, t0):
        last = data.index[t]
        part = strat.backtest(data.iloc[: t + 1])
        np.testing.assert_allclose(part.equity_curve.to_numpy(),
                                   full.equity_curve.iloc[: len(part.equity_curve)].to_numpy(), rtol=1e-12)
        pd.testing.assert_frame_equal(part.trades, _expected_cut(full.trades, last, execution))
        np.testing.assert_array_equal(part.signals["in_market"].to_numpy(),
                                      full.signals["in_market"].iloc[: t + 1].to_numpy())


@pytest.mark.parametrize("execution", ["next_open", "close"])
@pytest.mark.parametrize("name", list(_stop_strategies()))
def test_stops_prefix_invariant_events(name, execution, data):
    from backtest.event_driven import run_event_backtest

    strat = _stop_strategies()[name](fee_bps=5, slippage_bps=2, execution=execution, **STOP_LEVELS)
    full = run_event_backtest(strat, data, strict=False)
    fired = set(full.trades["reason"]) & PROTECTIVE
    assert len(fired) >= 2, fired
    t0 = data.index.get_loc(full.equity_curve.index[0])
    no_ids = lambda frame: frame.drop(columns=["order_id"])   # noqa: E731  (random uuids)
    for t in _cuts(data, full.trades, t0):
        last = data.index[t]
        part = run_event_backtest(strat, data.iloc[: t + 1], strict=False)
        pd.testing.assert_series_equal(part.equity_curve, full.equity_curve.iloc[: len(part.equity_curve)],
                                       check_exact=True)
        pd.testing.assert_series_equal(part.positions, full.positions.iloc[: len(part.positions)], check_exact=True)
        pd.testing.assert_frame_equal(no_ids(part.trades), no_ids(_expected_cut(full.trades, last, execution)),
                                      check_exact=True)
    # A cut with the strict engine (the strategy sees only data[:t+1] at every bar), after the first exit.
    first_exit = data.index.get_loc(full.trades.index[full.trades["reason"].isin(PROTECTIVE)][0])
    strict = run_event_backtest(strat, data.iloc[: first_exit + 6], strict=True)
    pd.testing.assert_series_equal(strict.equity_curve, full.equity_curve.iloc[: len(strict.equity_curve)],
                                   check_exact=True)
