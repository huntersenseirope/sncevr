# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""
tools/external_runners/backtrader_runner.py
===========================================
Runs QTS's same strategy on the same data with Backtrader.

Backtrader is GPLv3+: it is only a test tool, installed in a separate
environment (`requirements-compare.txt`) and launched in a subprocess by
`tools/compare_external.py`. It is not part of the app or the static site.
This file is QTS code written from scratch: it imports the library, it does not copy it.

Rules made equal to QTS (`execution="next_open"`):
* order decided with the signal of the close of t and executed at the open of t+1,
  without cheat-on-close. To invest everything at the open the quantity computed
  on that open is needed (an order sized on the previous close is rejected
  if the open rises): `Cerebro(cheat_on_open=True)` and `next_open()`.
  Inside `next_open()` of bar t+1 the indicators are still those of
  bar t, so the signal is t's: no look-ahead. From bar t+1
  only the open is read, which is the execution price;
* each trade's bar is derived from `order.executed.dt` (date recorded by the
  broker), not from the strategy's bar counter;
* quantity = cash / (open · (1 + fee)), fractional; commission as a
  percentage of the notional, on entry and exit, slippage 0;
* no operation before `start_index`: the first order is executed
  at the open of `start_index + 1`;
* position open at the end of the series: it is not closed, the last close counts without
  exit commission; a signal changed on the last bar is not executed and
  goes back to `pending_order`;
* the averages are the library's SMA indicator, the signal is level-based as
  in QTS: in position when short average > long average.
"""

from __future__ import annotations

import sys
import warnings
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import common  # noqa: E402

# Margin on the quantity: without it, floating-point rounding can make the order cost
# a tiny bit more than the cash and the broker rejects it. It weighs 1e-12 on the capital.
SIZE_MARGIN = 1e-12


def main(argv: list[str]) -> int:
    job = common.parse_args("backtrader", argv)
    return common.run(job, execute)


def execute(job: common.Job) -> int:
    pd = common.require(job, "pandas")
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")                  # SyntaxWarning in the library's sources
        bt = common.require(job, "backtrader")
    frame = common.load_frame(job)
    fixed_target = None if job.mode == "sma" else common.target_from_column(job, frame)
    start, fee, last = job.start_index, job.fee, len(frame) - 1

    class Runner(bt.Strategy):
        def __init__(self):
            self.fills, self.curve, self.problems = [], [], []
            if job.mode == "sma":
                self.fast = bt.indicators.SMA(self.data.close, period=int(job.config["short_window"]))
                self.slow = bt.indicators.SMA(self.data.close, period=int(job.config["long_window"]))

        def target(self, bar: int) -> int:
            """
            Signal of the close of `bar`, the last closed bar. Inside `next_open` of the next bar the
            indicators have not advanced yet: `[0]` is still the value of `bar`.
            """
            if job.mode != "sma":
                return fixed_target[bar]
            return int(self.fast[0] > self.slow[0])

        def on_open(self):
            bar = len(self.data) - 1                     # bar that is opening
            signal_bar = bar - 1
            if signal_bar < start:
                return
            want = self.target(signal_bar)
            size = self.position.size
            if want and not size:
                cash = self.broker.getcash()
                self.buy(size=cash / (self.data.open[0] * (1 + fee)) * (1 - SIZE_MARGIN))
            elif size and not want:
                self.close()

        def on_close(self):
            self.curve.append(self.broker.getvalue())

        # Backtrader calls different methods before, during and after the indicators' warm-up.
        prenext_open = nextstart_open = next_open = on_open
        prenext = nextstart = next = on_close

        def notify_order(self, order):
            if order.status == order.Completed:
                # Execution bar from the date the broker records, not from the strategy's counter:
                # so the trade's date is an independent check.
                when = pd.Timestamp(bt.num2date(order.executed.dt)).round("s")
                try:
                    bar = int(frame.index.get_loc(when))
                except KeyError:
                    self.problems.append(f"order executed on a date missing from the data: {when}")
                    return
                self.fills.append({"bar": bar, "side": "BUY" if order.isbuy() else "SELL",
                                   "price": float(order.executed.price), "size": abs(float(order.executed.size))})
            elif order.status in (order.Canceled, order.Margin, order.Rejected, order.Expired):
                self.problems.append(f"order {order.getstatusname()} on bar {len(self.data) - 1}")

        def stop(self):
            want = self.target(last) if last >= start else 0
            held = 1 if self.position.size else 0
            self.pending = "BUY" if want > held else "SELL" if want < held else None

    cerebro = bt.Cerebro(cheat_on_open=True, stdstats=False)
    cerebro.broker.setcash(job.cash)
    cerebro.broker.setcommission(commission=fee)         # fraction of the traded value (0.0005 = 5 bps)
    cerebro.adddata(bt.feeds.PandasData(dataname=frame[list(common.PRICE_COLUMNS)].astype(float), openinterest=None))
    cerebro.addstrategy(Runner)
    strategy = cerebro.run()[0]

    if strategy.problems:
        common.fail(job, "runner_error", "; ".join(strategy.problems[:5]))
    common.finish(job, bt.__version__, frame, strategy.fills, [float(v) for v in strategy.curve], strategy.pending)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
