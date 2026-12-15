# free signals: https://194-242-56-10.sslip.io/m/gh
"""
tools/external_runners/backtesting_runner.py
============================================
Runs QTS's same strategy on the same data with Backtesting.py.

Backtesting.py is AGPL-3.0: it is only a test tool, installed in a
separate environment (`requirements-compare.txt`) and launched in a subprocess
by `tools/compare_external.py`. It is not part of the app or the static site.
This file is QTS code written from scratch: it imports the library, it does not copy it.

Rules made equal to QTS (`execution="next_open"`):
* order decided at the close of bar t and executed at the open of t+1
  (`trade_on_close=False`), commission `fee` on entry and exit;
* fully invested: `buy()` without size uses all the cash, but in whole
  units. Prices are therefore divided by `PRICE_SCALE`, so one unit is worth a
  millionth of the original and the rounding weighs less than 1e-7 of the capital;
  the trades' prices go back to the original scale and so do the quantities;
* no operation before `start_index`: the first order is born at the close of
  that bar. Backtesting.py does not call `next()` on bar 0, which is why
  there is one extra bar in front of the series, equal to the first, that does not count;
* an order canceled by the library (insufficient margin) is an error,
  not a warning ignored;
* position open at the end of the series: it is not closed (`finalize_trades=False`);
  the order born on the last bar is not executed and goes back to `pending_order`;
* the averages are the library's SMA indicator (`backtesting.test.SMA`), the
  signal is level-based as in QTS: in position when short average > long.
"""

from __future__ import annotations

import sys
import warnings
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import common  # noqa: E402

PRICE_SCALE = 1e6      # whole units of Backtesting.py = millionths of the original unit
PAD_BARS = 1           # bar added at the front: `next()` starts from bar 1


def check_warnings(job: common.Job, caught) -> None:
    """
    An order canceled by the library (in 0.6.6: «Broker canceled the relative-sized order due
    to insufficient margin …») would change the trades silently: it is a runner error, code 4.
    """
    canceled = [str(w.message) for w in caught if "cancel" in str(w.message).lower()]
    if canceled:
        common.fail(job, "runner_error", "orders cancelled by Backtesting.py: " + "; ".join(canceled[:3]))


def main(argv: list[str]) -> int:
    job = common.parse_args("backtesting", argv)
    return common.run(job, execute)


def execute(job: common.Job) -> int:
    backtesting = common.require(job, "backtesting")
    lib_test = common.require(job, "backtesting.test")
    pd = common.require(job, "pandas")
    frame = common.load_frame(job)

    step = frame.index[1] - frame.index[0] if len(frame) > 1 else pd.Timedelta(days=1)
    padded = pd.concat([frame.iloc[[0]].set_axis([frame.index[0] - step]), frame])
    feed = pd.DataFrame({name.capitalize(): padded[name].to_numpy(dtype=float) for name in common.PRICE_COLUMNS},
                        index=padded.index)
    feed[["Open", "High", "Low", "Close"]] /= PRICE_SCALE
    fixed_target = None if job.mode == "sma" else common.target_from_column(job, frame)
    start = job.start_index
    state = {"pending": None}

    class Runner(backtesting.Strategy):
        def init(self):
            if job.mode == "sma":
                self.fast = self.I(lib_test.SMA, self.data.Close, int(job.config["short_window"]))
                self.slow = self.I(lib_test.SMA, self.data.Close, int(job.config["long_window"]))

        def next(self):
            bar = len(self.data) - 1 - PAD_BARS          # original bar just closed
            if bar < start:
                return
            target = int(self.fast[-1] > self.slow[-1]) if job.mode == "sma" else fixed_target[bar]
            held = 1 if self.position else 0
            if target and not held:
                self.buy()                               # executed at the open of the next bar
                state["pending"] = "BUY"
            elif held and not target:
                self.position.close()
                state["pending"] = "SELL"
            else:
                state["pending"] = None

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        test = backtesting.Backtest(feed, Runner, cash=job.cash, commission=job.fee, trade_on_close=False,
                                    exclusive_orders=False, finalize_trades=False)
        stats = test.run()
    check_warnings(job, caught)

    strategy = stats["_strategy"]
    trades = []
    for trade in [*strategy.closed_trades, *strategy.trades]:
        if trade.size <= 0:
            common.fail(job, "runner_error", "unexpected short trade: the strategy is long-only")
        size = float(trade.size) / PRICE_SCALE
        trades.append({"bar": int(trade.entry_bar) - PAD_BARS, "side": "BUY",
                       "price": float(trade.entry_price) * PRICE_SCALE, "size": size})
        if trade.exit_bar is not None:
            trades.append({"bar": int(trade.exit_bar) - PAD_BARS, "side": "SELL",
                           "price": float(trade.exit_price) * PRICE_SCALE, "size": size})
    equity = [float(v) for v in stats["_equity_curve"]["Equity"].to_numpy()[PAD_BARS:]]
    common.finish(job, backtesting.__version__, frame, trades, equity, state["pending"])
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
