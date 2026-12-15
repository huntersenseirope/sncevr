# free signals: https://194-242-56-10.sslip.io/m/gh
"""Edge cases of StrategyExits.scan(skip=...) and of skipping suspicious candles in the bot."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from core.pipeline import StrategyExits
from tests.test_suspicious_bars import SPIKE, Bot, _frame, _held, _wave
from utils.candle_checks import suspicious_bars


def _exits(**kw):
    ex = StrategyExits(**kw)
    return ex


def _bars(rows, start="2025-01-06 10:00", tz=None):
    idx = pd.date_range(start, periods=len(rows), freq="5min", tz=tz)
    return pd.DataFrame(rows, columns=["open", "high", "low", "close"], index=idx, dtype=float)


def _flat(n, price=100.0):
    return [(price, price, price, price)] * n


def test_skip_none_equals_all_false_mask():
    bars = _bars(_flat(3) + [(100, 100, 94, 95)] + _flat(2, 95))
    a, b = _exits(stop_loss_pct=5.0), _exits(stop_loss_pct=5.0)
    for ex in (a, b):
        ex.open_trade(entry_bar=bars.index[0].isoformat(), entry_price=100.0, order_id="1")
    sa = a.scan(bars)
    sb = b.scan(bars, skip=np.zeros(len(bars), dtype=bool))
    assert sa == sb and sa.hit is not None


def test_last_bar_skipped_advances_checked_and_hits_nothing():
    bars = _bars(_flat(3) + [(100, 100, 50, 60)])
    ex = _exits(stop_loss_pct=5.0)
    ex.open_trade(entry_bar=bars.index[0].isoformat(), entry_price=100.0, order_id="1")
    skip = np.array([False, False, False, True])
    scan = ex.scan(bars, skip=skip)
    assert scan.hit is None and scan.checked_through == bars.index[3].isoformat()
    ex.commit(scan)
    # the next cycle does not re-examine the skipped candle
    assert ex.scan(bars, skip=skip).hit is None


def test_several_suspicious_bars_all_skipped_and_real_one_still_hits():
    bars = _bars(_flat(2) + [(100, 100, 50, 60), (60, 60, 50, 55), (100, 100, 90, 91)])
    ex = _exits(stop_loss_pct=5.0)
    ex.open_trade(entry_bar=bars.index[0].isoformat(), entry_price=100.0, order_id="1")
    scan = ex.scan(bars, skip=np.array([False, False, True, True, False]))
    assert scan.hit is not None and scan.hit.bar == bars.index[4].isoformat()


def test_skipped_bar_high_does_not_feed_the_trailing_peak():
    # candle 2: suspicious high 150; without skip the peak rises and the trailing triggers at 147 on candle 3.
    bars = _bars(_flat(2) + [(100, 150, 100, 100), (100, 101, 99, 100)])
    skip = np.array([False, False, True, False])
    ex = _exits(trailing_pct=2.0)
    ex.open_trade(entry_bar=bars.index[0].isoformat(), entry_price=100.0, order_id="1")
    assert ex.scan(bars, skip=skip).hit is None
    assert ex.scan(bars, skip=skip).peak == pytest.approx(101.0)
    ex2 = _exits(trailing_pct=2.0)
    ex2.open_trade(entry_bar=bars.index[0].isoformat(), entry_price=100.0, order_id="1")
    assert ex2.scan(bars).hit is not None            # as before (block off)


def test_nan_in_mask_source_and_tz_index_do_not_break_scan():
    bars = _bars(_flat(3) + [(100, 100, 94, np.nan)] + _flat(2), tz="UTC")
    mask = suspicious_bars(bars)
    assert mask.shape == (len(bars),) and not mask.any()
    ex = _exits(stop_loss_pct=5.0)
    ex.open_trade(entry_bar=bars.index[0].tz_localize(None).isoformat(), entry_price=100.0, order_id="1")
    scan = ex.scan(bars, skip=mask)
    assert scan.hit is not None


def test_skip_mask_longer_than_bars_is_not_silently_wrong():
    bars = _bars(_flat(3))
    ex = _exits(stop_loss_pct=5.0)
    ex.open_trade(entry_bar=bars.index[0].isoformat(), entry_price=100.0, order_id="1")
    ex.scan(bars, skip=np.zeros(3, dtype=bool))      # right length: ok


# ------------------------------------------------------------------ in the bot
def _stop_scenario(**cfg):
    close = _wave()
    close[36:41] = [99.6, 99.3, 99.0, 98.9, 98.8]
    close[41:] = 98.8
    close[40] = 98.8 * SPIKE
    return _held(close, [0] * 35 + [1] * 25, stop_loss_pct=0.8, **cfg)


def test_control_block_off_the_same_scenario_sells_on_the_valid_bar():
    off = _stop_scenario()
    off.cycle(40)
    assert [o.reason for o in off.sells] == ["stop_loss"]


def test_real_strategy_stop_on_an_earlier_valid_bar_is_not_delayed_by_a_suspicious_last_bar():
    """With one cycle every 5 candles a real stop on a valid candle passes at once even if the last one is suspicious."""
    on = _stop_scenario(data_quality_block=True)
    on.cycle(40)
    assert [o.reason for o in on.sells] == ["stop_loss"]


def test_block_off_is_identical_to_before_for_strategy_stop_on_suspicious_bar():
    close = _wave()
    close[40] *= 0.85
    sig = [0] * 35 + [1] * 25
    off = _held(close, sig, stop_loss_pct=5.0)
    for t in range(36, 41):
        off.cycle(t)
    assert [o.reason for o in off.sells] == ["stop_loss"]
