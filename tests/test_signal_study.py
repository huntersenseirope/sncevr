# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""Signal study on its own: fixed-horizon returns after every entry."""

import json

import numpy as np
import pandas as pd
import pytest

from strategy.metrics import round_trip_stats
from strategy.quant_model import MovingAverageCrossover, StrategyParams
from strategy.research import CONFUSION_RULE, _fragility, signal_confusion, signal_study
from tests.conftest import FixedSignal
from utils.data_fetcher import generate_mock_ohlcv

#           0   1   2   3   4     5     6   7   8   9   10  11
CLOSE = [10, 10, 10, 10, 11, 12, 12, 15, 15, 15, 15, 16]
OPEN = [10, 10, 10, 10, 10.5, 11.5, 12, 14, 15, 15, 15, 15.5]
SIG = [0, 0, 1, 1, 0, 0, 1, 0, 0, 0, 1, 1]          # entries (0 → 1) at bars 2, 6 and 10


def _df(close=CLOSE, open_=OPEN, sig=SIG) -> pd.DataFrame:
    idx = pd.date_range("2024-01-01", periods=len(close), freq="D")
    return pd.DataFrame({"open": np.asarray(open_, dtype=float), "high": np.asarray(close, dtype=float),
                         "low": np.asarray(close, dtype=float), "close": np.asarray(close, dtype=float),
                         "sig": sig}, index=idx)


def _row(out, h):
    return next(r for r in out["horizons"] if r["horizon"] == h)


def test_known_jumps_close_entry():
    out = signal_study(FixedSignal(StrategyParams()), _df(), horizons=(1, 3))
    assert [e["date"] for e in out["events"]] == ["2024-01-03", "2024-01-07", "2024-01-11"]
    assert out["events"][0]["returns_pct"] == {"1": 0.0, "3": 20.0}
    assert out["events"][1]["returns_pct"] == {"1": 25.0, "3": 25.0}
    # The entry at bar 10 has only one bar after it: at 3 bars it stays out.
    assert out["events"][2]["returns_pct"]["1"] == pytest.approx((16 / 15 - 1) * 100, abs=1e-4)
    assert out["events"][2]["returns_pct"]["3"] is None

    h1, h3 = _row(out, 1), _row(out, 3)
    r1 = [0.0, 25.0, (16 / 15 - 1) * 100]
    assert h1["events"] == 3 and h1["excluded_events"] == 0
    assert h1["mean_pct"] == pytest.approx(np.mean(r1), abs=1e-4)
    assert h1["median_pct"] == pytest.approx(np.median(r1), abs=1e-4)
    assert h1["worst_pct"] == 0.0
    assert h1["positive_pct"] == pytest.approx(200 / 3, abs=0.01)
    assert h3["events"] == 2 and h3["excluded_events"] == 1
    assert h3["mean_pct"] == pytest.approx(22.5) and h3["worst_pct"] == pytest.approx(20.0)


def test_known_jumps_next_open_entry():
    out = signal_study(FixedSignal(StrategyParams()), _df(), horizons=(1, 3), entry="next_open")
    # Entry at the open of the bar after the signal, exit at the close of t + h.
    assert out["events"][0]["returns_pct"] == {"1": 0.0, "3": 20.0}
    assert out["events"][1]["returns_pct"]["1"] == pytest.approx((15 / 14 - 1) * 100, abs=1e-4)
    assert out["events"][1]["returns_pct"]["3"] == pytest.approx((15 / 14 - 1) * 100, abs=1e-4)
    assert out["events"][2]["returns_pct"]["1"] == pytest.approx((16 / 15.5 - 1) * 100, abs=1e-4)
    assert out["entry"] == "next_open"


def test_missing_open_falls_back_to_signal_close():
    open_ = list(OPEN)
    open_[7] = float("nan")              # bar after the signal of bar 6
    out = signal_study(FixedSignal(StrategyParams()), _df(open_=open_), horizons=(1,), entry="next_open")
    assert out["events"][1]["returns_pct"]["1"] == pytest.approx(25.0)   # from the close of bar 6 (12)


@pytest.mark.parametrize("entry", ["close", "next_open"])
def test_baseline_uses_every_valid_bar(entry):
    df = _df()
    out = signal_study(FixedSignal(StrategyParams()), df, horizons=(1, 3), entry=entry)
    close, open_ = df["close"].to_numpy(), df["open"].to_numpy()
    for h in (1, 3):
        t = np.arange(0, len(df) - h)
        base = close[t] if entry == "close" else open_[t + 1]
        ret = (close[t + h] / base - 1) * 100
        b = _row(out, h)["baseline"]
        assert b["bars"] == len(t)
        assert b["mean_pct"] == pytest.approx(ret.mean(), abs=1e-4)
        assert b["median_pct"] == pytest.approx(np.median(ret), abs=1e-4)
        assert _row(out, h)["excess_mean_pct"] == pytest.approx(_row(out, h)["mean_pct"] - b["mean_pct"], abs=2e-4)


def test_events_and_baseline_start_after_warmup():
    data = generate_mock_ohlcv("STUDY", period="2y")
    strat = MovingAverageCrossover(StrategyParams(short_window=10, long_window=30))
    out = signal_study(strat, data, horizons=(5,))
    sig = strat.generate_signals(data)["signal"]
    entries = sig.index[(sig == 1) & (sig.shift(1, fill_value=0) == 0)]
    entries = [d for d in entries if data.index.get_loc(d) > strat.warmup_bars()]
    assert [e["date"] for e in out["events"]] == [d.strftime("%Y-%m-%d") for d in entries]
    assert out["warmup_bars"] == 29
    assert _row(out, 5)["baseline"]["bars"] == len(data) - 29 - 5


@pytest.mark.parametrize("entry", ["close", "next_open"])
def test_truncating_data_does_not_change_earlier_events(entry):
    # The signal comes from generate_signals on the full data: allowed only if truncating the data does not
    # change the earlier events or their outcomes (assert_no_lookahead guarantees it for the strategies).
    data = generate_mock_ohlcv("STUDY", period="2y")
    strat = MovingAverageCrossover(StrategyParams(short_window=5, long_window=20))
    full = signal_study(strat, data, horizons=(1, 5, 20), entry=entry)
    for cut in (150, 300, 420):
        part = signal_study(strat, data.iloc[:cut], horizons=(1, 5, 20), entry=entry)
        cut_date = data.index[cut - 1].strftime("%Y-%m-%d")
        before = [e for e in full["events"] if e["date"] <= cut_date]
        assert [e["date"] for e in part["events"]] == [e["date"] for e in before]
        for short, long_ in zip(part["events"], before):
            for h, value in short["returns_pct"].items():
                assert value is None or value == long_["returns_pct"][h]


class WarmupSignal(FixedSignal):
    """Fixed signal with 4 warm-up bars: the signal before bar 4 must not count."""

    def warmup_bars(self) -> int:
        return 4


def test_only_true_entries_after_warmup_are_events():
    #       0  1  2  3  4  5  6  7  8  9  10 11
    sig = [0, 1, 0, 0, 1, 0, 1, 1, 0, 0, 1, 1]
    out = signal_study(WarmupSignal(StrategyParams()), _df(sig=sig), horizons=(1,))
    # Bar 1: before the warm-up. Bar 4: signal at 1 on the first valid bar, where the
    # previous signal is not yet defined: no transition observed (the backtest would buy
    # at bar 5, the study does not count it). Events at bars 6 and 10.
    assert [e["date"] for e in out["events"]] == ["2024-01-07", "2024-01-11"]
    assert out["warmup_bars"] == 4
    assert _row(out, 1)["baseline"]["bars"] == len(CLOSE) - 4 - 1


def test_entry_on_first_valid_bar_is_not_an_event():
    sig = [1] * len(CLOSE)
    out = signal_study(FixedSignal(StrategyParams()), _df(sig=sig), horizons=(1,))
    assert out["events"] == [] and _row(out, 1)["events"] == 0


@pytest.mark.parametrize("bad", [float("nan"), 0.0, -1.0, float("inf")])
def test_invalid_close_is_rejected(bad):
    close = list(CLOSE)
    close[5] = bad
    with pytest.raises(ValueError, match="close"):
        signal_study(FixedSignal(StrategyParams()), _df(close=close), horizons=(1,))


def test_invalid_close_before_warmup_is_ignored():
    close = list(CLOSE)
    close[1] = float("nan")
    sig = [0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 1, 1]
    out = signal_study(WarmupSignal(StrategyParams()), _df(close=close, sig=sig), horizons=(1,))
    assert [e["date"] for e in out["events"]] == ["2024-01-07", "2024-01-11"]


def test_no_negative_zero_in_output():
    close = [10, 10, 10, 10, 10, 10, 10, 9, 10, 10, 10, 10]
    sig = [0, 0, 1, 0, 1, 0, 1, 0, 0, 0, 0, 0]        # outcomes at 1 bar: 0, 0, −10%
    out = signal_study(FixedSignal(StrategyParams()), _df(close=close, sig=sig), horizons=(1,))
    row = _row(out, 1)
    assert row["median_pct"] == 0.0 and str(row["median_pct"]) == "0.0"
    assert all(str(v) != "-0.0" for e in out["events"] for v in e["returns_pct"].values())


def test_fragility_matches_round_trip_stats():
    pnl = [0.02, 0.03, -0.09, 0.01, -0.12, 0.025, -0.01]
    idx = pd.date_range("2024-01-01", periods=2 * len(pnl), freq="D")
    trades = pd.DataFrame({"side": ["BUY", "SELL"] * len(pnl),
                           "price": [p for r in pnl for p in (100.0, 100.0 * (1 + r))]}, index=idx)
    assert round(_fragility(np.asarray(pnl)), 4) == round_trip_stats(trades)["fragility_ratio"]
    assert _fragility(np.asarray([-0.01, -0.02])) is None          # no gain
    assert _fragility(np.asarray([0.05, -0.01])) == 0.0            # no tail loss


def test_no_events_gives_empty_rows():
    out = signal_study(FixedSignal(StrategyParams()), _df(sig=[0] * len(CLOSE)), horizons=(1,))
    assert out["events"] == []
    row = _row(out, 1)
    assert row["events"] == 0 and row["mean_pct"] is None and row["fragility_ratio"] is None
    assert row["baseline"]["bars"] == len(CLOSE) - 1


def test_rejects_invalid_arguments():
    strat = FixedSignal(StrategyParams())
    for horizons in ((), (0,), (-1, 5), (1.5,), (5, 5)):
        with pytest.raises(ValueError):
            signal_study(strat, _df(), horizons=horizons)
    with pytest.raises(ValueError):
        signal_study(strat, _df(), entry="open")
    with pytest.raises(ValueError):
        signal_study(strat, _df().drop(columns="open"), entry="next_open")


def test_result_is_plain_json():
    out = signal_study(FixedSignal(StrategyParams()), _df(), horizons=(1, 3))
    assert json.loads(json.dumps(out, allow_nan=False)) == out


# ------------------------------------------------------- 2×2 table
def _cell(out, h):
    return next(r for r in out["horizons"] if r["horizon"] == h)


def test_confusion_cells_match_hand_count():
    # At 1 bar, without costs: rise = close(t+1) > close(t). Bars t = 0…10 (the last, 11, has no future).
    #  t     0  1  2  3  4  5  6  7  8  9  10
    # sig    0  0  1  1  0  0  1  0  0  0  1
    # rise n  n  n  S  S  n  S  n  n  n  S     → hits 3 (t3, t6, t10), false alarms 1 (t2),
    #                                                misses 1 (t4), correct flat 6
    out = signal_confusion(FixedSignal(StrategyParams()), _df(), horizons=(1,))
    cell = _cell(out, 1)
    assert (cell["hits"], cell["false_alarms"], cell["misses"], cell["correct_flat"]) == (3, 1, 1, 6)
    assert cell["bars"] == 11
    assert cell["precision_pct"] == 75.0 and cell["recall_pct"] == 75.0
    assert cell["rise_share_pct"] == round(4 / 11 * 100, 2)
    assert out["fee_bps"] == 0.0 and out["threshold_pct"] == 0.0 and out["warmup_bars"] == 0 and out["bars"] == 12
    assert out["rule"] == CONFUSION_RULE and "2 ×" in CONFUSION_RULE
    # A 3 bars: t = 0…8; close(t+3) > close(t) per t = 1 (11), 2 (12), 3 (12), 4 (15), 5 (15), 6 (15)…
    cell3 = _cell(signal_confusion(FixedSignal(StrategyParams()), _df(), horizons=(3,)), 3)
    close = np.asarray(CLOSE, dtype=float)
    t = np.arange(0, 9)
    rise = close[t + 3] > close[t]
    pred = np.asarray(SIG)[t] == 1
    assert cell3["hits"] == int((pred & rise).sum()) and cell3["misses"] == int((~pred & rise).sum())
    assert cell3["false_alarms"] == int((pred & ~rise).sum()) and cell3["bars"] == 9


def test_confusion_excludes_last_h_bars():
    # On the final rise bar 11 (sig 1) has no 1-bar future: it does not count; at 5 bars bars 0…6 remain.
    out = signal_confusion(FixedSignal(StrategyParams()), _df(), horizons=(1, 5))
    assert _cell(out, 1)["bars"] == len(CLOSE) - 1
    assert _cell(out, 5)["bars"] == len(CLOSE) - 5
    # A horizon longer than the data gives no bars and no percentage (zero denominators).
    empty = _cell(signal_confusion(FixedSignal(StrategyParams()), _df(), horizons=(50,)), 50)
    assert empty["bars"] == 0 and empty["precision_pct"] is None and empty["recall_pct"] is None
    assert empty["rise_share_pct"] is None


def test_confusion_cells_sum_to_evaluated_bars():
    data = generate_mock_ohlcv("CONF", period="2y")
    strat = MovingAverageCrossover(StrategyParams(short_window=5, long_window=20))
    out = signal_confusion(strat, data, horizons=(1, 5, 20))
    assert out["warmup_bars"] == 19 and out["bars"] == len(data)
    for h in (1, 5, 20):
        c = _cell(out, h)
        assert c["hits"] + c["false_alarms"] + c["misses"] + c["correct_flat"] == c["bars"] == len(data) - 19 - h
    flat = signal_confusion(FixedSignal(StrategyParams()), _df(), horizons=(2, 3))
    for h in (2, 3):
        c = _cell(flat, h)
        assert c["hits"] + c["false_alarms"] + c["misses"] + c["correct_flat"] == c["bars"] == len(CLOSE) - h


def test_confusion_rise_must_beat_round_trip_cost():
    # 4 → 4.25 = +6.25% exact in binary; threshold = 2 × 312.5 bp = 6.25%: equal is not a rise.
    close = [4.0, 4.25, 4.25, 4.5, 4.5, 4.5]
    sig = [1, 0, 1, 0, 0, 0]
    df = _df(close=close, open_=close, sig=sig)
    at_threshold = _cell(signal_confusion(FixedSignal(StrategyParams()), df, horizons=(1,), fee_bps=312.5), 1)
    assert at_threshold["hits"] == 0 and at_threshold["false_alarms"] == 1 + 1      # t0 (+6.25 %) and t2 (+5.88 %)
    assert at_threshold["misses"] == 0
    below = signal_confusion(FixedSignal(StrategyParams()), df, horizons=(1,), fee_bps=312.4)
    assert _cell(below, 1)["hits"] == 1 and _cell(below, 1)["false_alarms"] == 1
    assert below["threshold_pct"] == 6.248 and below["fee_bps"] == 312.4
    free = _cell(signal_confusion(FixedSignal(StrategyParams()), df, horizons=(1,)), 1)
    assert free["hits"] == 2 and free["false_alarms"] == 0


def test_confusion_threshold_has_no_binary_noise():
    # 100 → 102 is +2% «exact» in decimal but 102/100 − 1 = 0.020000000000000018 in binary: with threshold 2 × 100 bp = 2%
    # the return equals the threshold, so it is not a rise (the last bar has no t + 1).
    close = [100.0, 102.0, 102.0]
    df = _df(close=close, open_=close, sig=[1, 0, 0])
    assert close[1] / close[0] - 1 > 0.02, "the binary noise is really there"
    at = _cell(signal_confusion(FixedSignal(StrategyParams()), df, horizons=(1,), fee_bps=100.0), 1)
    assert at["hits"] == 0 and at["false_alarms"] == 1 and at["misses"] == 0
    below = _cell(signal_confusion(FixedSignal(StrategyParams()), df, horizons=(1,), fee_bps=99.9), 1)
    assert below["hits"] == 1 and below["false_alarms"] == 0


def test_confusion_prefix_matches_full():
    # The signal is computed once (allowed for assert_no_lookahead): truncating the data gives the same counts
    # the whole series restricted to the bars with t + h < k.
    data = generate_mock_ohlcv("CONF", period="2y")
    strat = MovingAverageCrossover(StrategyParams(short_window=5, long_window=20))
    sig = strat.generate_signals(data)
    close, signal = sig["close"].to_numpy(float), sig["signal"].to_numpy(float)
    for k in (150, 300, 420):
        part = signal_confusion(strat, data.iloc[:k], horizons=(1, 5, 20), fee_bps=5.0)
        for h in (1, 5, 20):
            t = np.arange(19, k - h)
            rise = close[t + h] / close[t] - 1 > 2 * 5.0 / 10_000
            pred = signal[t] == 1
            c = _cell(part, h)
            assert (c["hits"], c["false_alarms"], c["misses"], c["correct_flat"]) == (
                int((pred & rise).sum()), int((pred & ~rise).sum()), int((~pred & rise).sum()),
                int((~pred & ~rise).sum()))


def test_confusion_rejects_invalid_arguments():
    strat = FixedSignal(StrategyParams())
    for horizons in ((), (0,), (-1, 5), (1.5,), (5, 5), (True,)):
        with pytest.raises(ValueError):
            signal_confusion(strat, _df(), horizons=horizons)
    for fee in (-1.0, float("nan"), float("inf"), 10_000.0):
        with pytest.raises(ValueError, match="fee_bps"):
            signal_confusion(strat, _df(), horizons=(1,), fee_bps=fee)
    close = list(CLOSE)
    close[5] = float("nan")
    with pytest.raises(ValueError, match="close"):
        signal_confusion(strat, _df(close=close), horizons=(1,))


def test_confusion_is_plain_json():
    out = signal_confusion(FixedSignal(StrategyParams()), _df(), horizons=(1, 3), fee_bps=5.0)
    assert json.loads(json.dumps(out, allow_nan=False)) == out
    assert all(type(v) in (int, float, type(None)) for c in out["horizons"] for v in c.values())
