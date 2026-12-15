---
name: strategy-change
description: Procedure to add or modify a strategy, the backtest or the metrics of QuantTradingSystem without introducing look-ahead, wrong costs or distorted comparisons. Use it for every change to strategy/quant_model.py, core/engine.py or the /api/backtest endpoint.
---

# Changing strategies and backtest

## 1. Before writing code
- Read `strategy/quant_model.py` (`BaseStrategy`, `MovingAverageCrossover`, `compute_metrics`)
  and `tests/test_quant_model.py`, in particular `test_backtest_has_no_lookahead`.
- Write the strategy's rule in one sentence: when it is long, when it is flat, with which parameters.

## 2. New strategy
- A subclass of `BaseStrategy` with a unique `name` and `generate_signals(data)` that
  returns a copy of `data` with at least:
  - `signal`: desired position at the bar's close (0 flat, 1 long)
  - `position`: `signal.diff()` (+1 BUY, -1 SELL, 0 hold)
- The signal of bar t uses only data up to and including t: no `shift(-1)`, no
  centred averages, no indicators computed on the whole series and then reused backwards.
- Clear errors (`ValueError`) for missing columns or insufficient data, like the existing strategy.
- New parameters in `StrategyParams` with validation in `__post_init__`.
- `warmup_bars()`: index of the first bar with all the indicators defined (0 if none are needed).
  The backtest evaluates strategy and Buy & Hold only from there.
- Do not touch `BaseStrategy.backtest`: it already applies the one-bar delay and the costs.
- Registry: declare in the class body `params_class` (its dataclass, with all the
  fields of `COMMON_PARAM_FIELDS`), `label`, `description` and `param_specs` (one `ParamSpec` per
  specific field, in the same order as the dataclass, with type (int, float or choice) and limits or choices): this way the strategy registers itself
  (`__init_subclass__`) and is chosen by name by the API and the site (`strategy=`, `GET /api/strategies`), the studies and the bot
  (`STRATEGY`, `STRATEGY_PARAMS`). Without `params_class` in the body it is not registered (the tests' classes).
  A name already used or inconsistent `param_specs` = `TypeError` at import. A concrete strategy in
  `strategy/` must be registered (`tests/test_strategy_registry.py`). Training/test and grid
  remain only for the moving averages (`web.studies.check_study_strategy`), except training/test with
  `strategies=`.
- To build a strategy from the parameters use `strategy_from_params(params)` or
  `make_strategy(name, fields)`, not a hand-written `MovingAverageCrossover(...)`.

## 3. Rules that do not change
- The position held at t is the signal of t-1 (`shift(1)` in `backtest`).
- The order executes at the open of bar t (`execution="next_open"`, default): the entry
  bar returns open→close, the exit bar previous close→open. `execution="close"`
  (close of the signal bar) is only for comparison: do not use it to present results.
- Returns, costs, trade prices and the effective position come out of a single function,
  `position_path` (`position_returns` is its wrapper without stops)
  (`strategy/quant_model.py`), also used by `research.window_returns` and, in matrix form, by
  `optimization.sma_grid_vectorized`: a change to the formula must be made there.
- Costs are `fee_bps` at every position change, on the execution bar, in multiplicative
  form: `(1 − fee_bps/10000)`.
- Stop loss, take profit and trailing stop (`stop_loss_pct`, `take_profit_pct`, `trailing_pct`, normally
  off) live only in `position_path`: levels from the executed entry price; gap at the open
  -> exit at the open; candle touching stop and target -> stop (cautious rule); trailing from the high
  of the **previous** bars; entry bar with `next_open` only low/high, exit at
  min(level, open) for stop and trailing (the level exceeds the open if s > sl/(1 − sl)); no check
  on the bar of the signal exit; no re-entry until the signal goes back to 0. The bot applies them
  only if set (`STOP_LOSS_PCT`, `TAKE_PROFIT_PCT`, `TRAILING_PCT`) with the rule of the
  event-driven `close` backtest (`core.pipeline.StrategyExits`, `EXIT_BOT_RULE`): from the candle closed
  after the purchase one, sale at the level, without lens. Every change comes with the prefix test
  (`test_stops_are_prefix_invariant`: `backtest(data[:t+1])` = start of `backtest(data)`) and with the
  parity bot = event-driven `close` backtest with the stops (`tests/test_bot_exits.py`).
- `position_size_pct` < 100: at every BUY that share of the cash is invested and it is **not rebalanced**
  until the sale (`scale_exposure`, called after the returns at 100%; never «share × return
  per bar»). At 100% the function is not called and the results stay bit-identical. Buy &
  Hold stays at 100%; the matrix grid delegates to `grid_search`.
- A signal that changes on the last bar is not a trade: it goes in `metrics["pending_order"]`.
- The live bot (`core/engine.py`) in intraday uses only closed bars: the last bar still
  forming is discarded before `latest_signal`.
- The default broker stays `paper`.

## 4. Mandatory tests (tests/test_quant_model.py)
- Signals equal to the definition on hand-built data (like `test_signals_match_sma_definition`).
- Look-ahead: on an always-rising series the first bar with `signal == 1` does not gain.
- Look-ahead by truncation (`tests/test_lookahead.py`): `assert_no_lookahead(strategy, mock_data)` of `strategy/lookahead.py` must pass. The test `test_every_strategy_has_no_lookahead` applies it by itself to every concrete subclass of `BaseStrategy`; for recursive indicators (EMA, RSI) or stateful signals measure the dependence on the history with `check_recursive` and report it.
- Execution (`tests/test_execution.py`): on hand-built data the jump between the signal's close and
  the next open is not gained and the trades have the date and open of the execution bar.
- Costs: with `fee_bps > 0` the return is lower than with `fee_bps = 0`.
- Parity with the event-driven backtest (`tests/test_event_driven.py`, `backtest/event_driven.py`): same
  trades and prices, equal equity once the known commission factor is removed (`expected_event_equity`).
  If a change to the vectorized one breaks it, find the rule that differs: do not widen the tolerances.
- Invalid parameters and insufficient data raise `ValueError`.
- Only mock or built data: no network call.

## 5. Verification and report
- `python -m pytest -q` (it also starts from the end-of-turn hook).
- Report in a table, on the same mock data and same capital: total return, CAGR,
  Sharpe, max drawdown and number of trades of the strategy, next to Buy & Hold
  (`buy_and_hold_return_pct`: same start after the warm-up, same execution, entry
  commission). To compare strategies with different warm-ups pass the same `start`.
- In the report's table add beta, alpha, tracking error (`relative_metrics`) and the risk profile
  (`risk_profile`) of strategy and Buy & Hold (from the `/api/backtest` response or from `web.report`).
- If you compare with backtesting.py or Backtrader, use the same data, commissions and
  execution rule (order decided at the close of t, executed at the open of t+1: QTS's `next_open`,
  the default of Backtrader and backtesting.py) and explain the differences.
- Always state the execution rule used (`metrics["params"]["execution"]`) and, if present,
  `pending_order` and `open_missing_bars`.
- Do not present a backtest as a forecast of future returns.
