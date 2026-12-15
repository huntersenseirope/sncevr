# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""
web/studies.py
==============
Out-of-sample studies for the API and the serverless site: training/test
validation, Monte Carlo on closed trades and
signal study, in-sample SMA grid
and the same backtest on several symbols;
genetic search in the training/test validation.

The same code serves `main.py` (GET /api/backtest/holdout, /monte-carlo,
/signal-study, /grid and /multi) and the dashboard on GitHub Pages, which runs it with Pyodide as
`web/static_api.py`: that is why the module is pure (only numpy, pandas and
`strategy/`), with no network, FastAPI or `config` imports at module level.

* `check_query`: checks the names and repetitions of the parameters (a parameter
  repeated with different values is an error; an unknown one that resembles a
  backtest parameter or a study option is an error with the
  suggestion; the other unknown ones are ignored, as in /api/backtest) and
  returns one value per key.
* `parse_holdout_options`, `parse_mc_options`, `parse_signal_options`,
  `parse_grid_options`, `parse_multi_options`: read
  the study's options from that dictionary (the request's query or the
  browser's parameters) and raise `ValueError` with the same message in both
  cases (the API returns it as a 422). In the messages the received value is
  cut to 40 characters; a value over 300 characters is rejected before
  converting it.
* `run_holdout`, `run_monte_carlo`, `run_signal_study`, `run_grid`: the study on
  already loaded data; `run_multi` instead receives a function that loads the data of one
  symbol; they return a JSON dictionary of plain Python types only (no
  np.int64 or np.float64, non-finite values as None).
* `holdout`, `monte_carlo`, `signal_study`, `grid`: like the endpoints, for the static
  site (backtest parameters with `static_api.parse_params`, data with
  `static_api.load_data`); `multi(params, csv_texts)` with one snapshot text per
  symbol ({symbol: csv or None}) and `multi_symbols(params)` to know which ones to load.

`grid` and GET /api/backtest/grid (options `short_windows`, `long_windows`,
`metric` = sharpe | total_return | cagr | max_drawdown; cells = short < long pairs, 1–400):
    {"metric", "metric_key", "short_windows": [int], "long_windows": [int],
     "cells_count", "evaluated_count",
     "cells": [{"short_window", "long_window", "total_return_pct", "cagr_pct", "sharpe_ratio",
                "max_drawdown_pct", "num_trades", "round_trips", "sample_warning", "value"}],
                                                                 # order of the lists; null if long > bars − 29
     "best": cell | null, "start", "end", "bars", "bars_per_year",
     "buy_and_hold": {"total_return_pct", "cagr_pct", "annual_volatility_pct", "sharpe_ratio",
                      "max_drawdown_pct"},                       # same period and capital as the cells
     "params": {"initial_capital", "fee_bps", "slippage_bps", "execution", "position_size_pct",
                "stop_loss_pct", "take_profit_pct", "trailing_pct"},
     "note": 'in-sample choice: verify it in "Training and test"',
     "symbol", "interval", "period", "data_source"}
All the cells start from the same beginning (warm-up of the largest long window): a cell
coincides with /api/backtest of the same windows when its long is the largest of the grid,
otherwise with the backtest from the same `start`.

`multi` and GET /api/backtest/multi (option `symbols`, 1 to 6, required):
    {"symbols": [str], "failed_count", "mock_count", "params", "note", "interval", "period",
     "rows": [{"symbol", "data_source", "data_warning", "error": null | str, "start", "end", "bars", "bars_per_year",
               "final_equity", "total_return_pct", "cagr_pct", "annual_volatility_pct", "sharpe_ratio",
               "sortino_ratio", "max_drawdown_pct", "num_trades", "round_trips", "win_rate_pct",
               "exposure_pct", "buy_and_hold_return_pct", "buy_and_hold": {as in `grid`},
               "excess_return_pct"}],       # error row: same keys, null except symbol and error
     "average": {"symbol": "average", "count", "mock_excluded", "total_return_pct", "cagr_pct", "sharpe_ratio",
                 "max_drawdown_pct", "num_trades", "win_rate_pct", "exposure_pct",
                 "buy_and_hold_return_pct", "buy_and_hold": {…}, "excess_return_pct"} | null}
Every successful row has the /api/backtest metrics for that symbol (`metrics` and
`benchmark_metrics`); a symbol that fails does not stop the others. `data_warning` = simulated data
(mock): those rows stay out of the average if at least one symbol has real data (on the static site
a symbol without a snapshot uses the mock and the same rule applies).

`gap_study` and GET /api/backtest/gap-study (option `symbols`, 1 to 6, optional: without it,
the backtest's `symbol` applies; fixed thresholds 2, 4 and 6 %, no options; daily candles only, `interval=1d`,
otherwise 422 GAP_DAILY_TEXT: the default backtest is at 5m, so the study answers 422 until
`interval=1d` is chosen):
    {"symbols": [str], "thresholds": [2, 4, 6], "fee_bps", "slippage_bps", "failed_count", "mock_count",
     "interval", "period", "note",
     "rows": [{"symbol", "data_source", "data_warning", "error": null | str,
               "days", "start", "end", "baseline": {"days", "positive_pct", "mean_pct", "median_pct"},
               "rows": [{"threshold", "direction": "down" | "up", "events", "positive_pct", "mean_pct",
                         "median_pct", "worst_pct", "mean_ci95_pct": [low, high] | null,
                         "excess_mean_pct", "sample_warning"}],
               "events": [{"date", "gap_pct", "outcome_pct"}]}],   # error row: null except symbol and error
     "pooled": {"count", "mock_excluded", "thresholds", "fee_bps", "slippage_bps", "days", "baseline", "rows", "note"}
                | null}
Costs and slippage are the backtest's (`fee_bps`, `slippage_bps`); the outcome is open → close of the same
day with the costs of one entry and one exit (`research.gap_study`). `pooled` puts together the events and the
baseline of the successful rows with real data (only if they are all simulated does it use them all; `mock_excluded` says how many it
left out); null if no row succeeded. A symbol that fails does not stop the others. `dataset` with
this study is a 422 as for `multi`. The bot does not change.

`holdout` and GET /api/backtest/holdout with `method` (grid default | genetic) and
`seed` (0–4294967295, default 12345, read only with genetic; with grid it is ignored):
    today's response plus "method": "grid" | "genetic" and "genetic": null | {
        "seed", "population": 16, "generations": 10, "elite": 2, "tournament": 3, "mutation_rate": 0.2,
        "space": {"short_window": [min, max], "long_window": [min, max]},
        "history": [best score after each generation | null], "evaluations", "valid", "shown"}
`space` comes from short_windows and long_windows, narrowed to the values that can be in a valid
pair: short from min(short_windows) to min(max(short_windows), max(long_windows) − 1), long from
max(min(long_windows), min(short_windows) + 1) to max(long_windows). `history` has one entry per
generation: null until the search has found no valid combination (rare, only at the start),
then the best score, which does not go down.
With genetic the choice is made by `optimization.genetic_search` on the training only (at most 16 × 11 = 176
evaluations, no limit of 40 candidates); on equal scores the first evaluated combination wins.
`candidates` are the first 20 rows, the choice first (`chosen_index` = 0) and then the other valid ones from the
highest score (on ties in evaluation order); `candidates_count` = `genetic.valid`.
422 errors, same text for the API and the static site: «method must be one of grid, genetic, received …»,
«seed must be an integer between 0 and 4294967295, received …», «No combination: with method=genetic
min short < max long is needed (short_windows and long_windows).», «No valid combination
found by the genetic search: widen the ranges of short_windows and long_windows (short <
long is needed) or change seed.». A response without `method` (older server) is a grid.

`holdout` (all off by default; every candidate row always has `sample_warning`, fewer than 30
closed trades on the training):
    `min_round_trips` (0–500, 0 = off): rows with fewer closed trades have "excluded" and "excluded_reason" and cannot
        be chosen; the response has "min_round_trips" only if > 0; no eligible row: 422.
    `strategies` (1–4 registered names, grid only, at most 40 candidates): candidates have "strategy"; the response
        has "chosen_strategy", "strategy_counts" and "selection_note" only with it.
    `select` (score | eb): with eb the response has "select" and "eb", and every row has "eb".

`dataset` parameter of holdout, monte_carlo, signal_study and grid (and of the
endpoints): the `assumptions.dataset_sha256` fingerprint of a backtest fixes the data (rule and texts in `web/report.py`,
block «Repeatable data»). The response does not change shape: with the same data it is identical to the one without dataset.
Wrong format → 422 «dataset must be a SHA-256 fingerprint …»; data no longer available → 404 in the API
and `DatasetUnavailableError` here, same text. With several symbols (`multi`, `multi_symbols`) a valid dataset
is a 422 «dataset does not apply with several symbols: …».

Limits (public endpoints on a 1 GB VM):
at most 40 candidates (with the genetic search 176 evaluations), n ≤ 2000 scenarios (bands only if n · (trades + 1) ≤
2 000 000, see `research.monte_carlo`), at most 5 horizons ≤ 250 bars and,
in the signal study's response, the last 500 events (`events_total`
counts them all, `events_truncated` says whether they were cut; the statistics
always use all the events).
Grid: at most 400 cells, computed in blocks of at most 1 000 000 elements
(pairs × bars); with a share < 100% or with stop, take profit or trailing every cell is a backtest of
its own, so at most 40 cells and 800 000 cells × bars. Several symbols: at most 6.
All the studies use the vectorized engine.

`fitness_study` and GET /api/backtest/fitness-study (no options; `strategy/fitness.py`): the fitness
rule applied day by day to the vectorized backtest, with the pause simulated; `interval` 1wk and 1mo are a 422
(FITNESS_INTERVAL_TEXT) and fewer than 61 evaluated days too.

`strategy` parameter: Monte Carlo, signal study and several symbols use the
chosen strategy (`strategy_from_params`); training/test and grid search moving-average pairs and apply only
to `moving_average_crossover`, except training/test with `strategies` (`check_study_strategy`, 422 «… only applies to strategy=moving_average_crossover …»,
before the study's options). The responses have no new keys.
"""

from __future__ import annotations

import difflib
import math
import re

import numpy as np
import pandas as pd

from strategy import fitness, research
from strategy.quant_model import (
    DEFAULT_STRATEGY,
    MovingAverageCrossover,
    StrategyParams,
    all_strategy_fields,
    strategy_from_params,
    strategy_names,
)

# ------------------------------------------------------------- Limits and defaults
TRAIN_FRAC_DEFAULT, TRAIN_FRAC_MIN, TRAIN_FRAC_MAX = 0.7, 0.5, 0.9
OBJECTIVES = ("jesse", "sharpe", "total_return")
DEGRADE_THRESHOLD_DEFAULT = 0.5
SHORT_WINDOWS_DEFAULT = (5, 10, 20, 30, 50)
LONG_WINDOWS_DEFAULT = (50, 100, 150, 200)
SHORT_WINDOW_RANGE = (1, 400)         # like the Query parameters of /api/backtest
LONG_WINDOW_RANGE = (2, 500)
MAX_CANDIDATES = 40
# Genetic search in the holdout: fixed population and generations, not
# exposed (at most 16 × 11 = 176 evaluations on the training); seed like the Monte Carlo.
METHODS = ("grid", "genetic")
HOLDOUT_SEED_DEFAULT = 12345
MIN_ROUND_TRIPS_RANGE = (0, 500)      # minimum closed trades on the training; 0 = off
SELECTS = ("score", "eb")             # how the best is chosen in the holdout
MAX_STRATEGIES = 4                    # strategies to compare in the holdout
STRATEGIES_GENETIC_TEXT = ("strategies only applies with method=grid: the genetic search looks for numbers in a range "
                           "and does not choose between strategies")
GENETIC_POPULATION = 16
GENETIC_GENERATIONS = 10
GENETIC_SHOWN = 20
HOLDOUT_NOTE = ("a single training/test cut: rerunning it after seeing the test amounts to choosing on the test; "
                                "for an honest check use walk_forward with the final period held out")

MC_N_DEFAULT, MC_N_MAX = 1000, 2000
MC_SEED_DEFAULT = 12345
MC_METHODS = ("shuffle", "bootstrap")
MC_BANDS_DEFAULT = True

HORIZONS_DEFAULT = (1, 5, 20)
MAX_HORIZONS = 5
MAX_HORIZON = 250
ENTRIES = ("close", "next_open")
MAX_EVENTS = 500                      # signal events in the response: the last

# Parameters of BacktestRequest (main.py; a test checks they coincide) and study options.
BACKTEST_PARAMS = ("symbol", "short_window", "long_window", "period", "interval", "initial_capital", "fee_bps",
                   "execution", "slippage_bps", "stop_loss_pct", "take_profit_pct", "trailing_pct",
                   "trailing_channel_bars", "position_size_pct", "dataset", "strategy")
STUDY_OPTIONS = ("train_frac", "objective", "degrade_threshold", "short_windows", "long_windows",
                 "n", "seed", "method", "bands", "horizons", "entry", "metric", "symbols", "min_round_trips",
                 "strategies", "select")
# Also the strategies' fields: `rsi_windw` → «maybe 'rsi_window'?».
_KNOWN = BACKTEST_PARAMS + STUDY_OPTIONS + tuple(sorted(all_strategy_fields()))
# Studies that search moving-average pairs (= web.report.MA_ONLY_STUDIES) and their name in the messages.
STUDY_MA_ONLY_TEXT = ("{label} only applies to strategy=moving_average_crossover (it tries moving-average pairs), "
                                            "received strategy={strategy}: with this strategy use the backtest, Monte Carlo, the signal "
                                            "study or multiple symbols")
_MA_ONLY_LABELS = {"holdout": "The training/test study", "grid": "The grid"}
# Parameters of the backtest only (GET /api/backtest and POST /api/jobs kind=backtest): the studies ignore them, as
# before. Excluded from the suggestion because `atr_window` resembles `rsi_window`, a strategy field; also
# written with capitals, spaces or hyphens (`ATR_WINDOW`, `atr-window`), as `check_query` normalises them.
_BACKTEST_ONLY = ("engine", "trade_quantity", "costs_breakdown", "sizer", "risk_pct", "atr_mult", "atr_window",
                  "rating_filter")
MAX_TEXT = 300                        # characters of a value: beyond that, error before int() and float()
_ECHO = 40                            # characters of the received value repeated in the messages

# Grid and several symbols.
GRID_MAX_CELLS = 400
GRID_MAX_MATRIX = 1_000_000           # pairs × bars per block of `sma_grid_in_blocks` (≈ 8 MB per matrix)
# Slow branch (share < 100% or exits on): `sma_grid_vectorized` switches to `grid_search`, one backtest
# per cell; the studies' block would stay busy for tens of seconds. At most 40 cells
# (like the holdout's candidates) and 800 000 cells × bars (40 cells over 20 000 bars).
GRID_MIN_BARS = 30                    # bars evaluated at least for each cell: long ≤ bars − 29
GRID_SLOW_MAX_CELLS = MAX_CANDIDATES
GRID_SLOW_MAX_MATRIX = 40 * 20_000
GRID_METRICS = {"sharpe": "sharpe_ratio", "total_return": "total_return_pct", "cagr": "cagr_pct",
                "max_drawdown": "max_drawdown_pct"}
GRID_NOTE = 'in-sample choice: verify it in "Training and test"'
GRID_CELL_METRICS = ("total_return_pct", "cagr_pct", "sharpe_ratio", "max_drawdown_pct", "num_trades",
                     "round_trips")
MULTI_MAX_SYMBOLS = 6
MULTI_ROW_METRICS = ("start", "end", "bars", "bars_per_year", "final_equity", "total_return_pct", "cagr_pct",
                     "annual_volatility_pct", "sharpe_ratio", "sortino_ratio", "max_drawdown_pct", "num_trades",
                     "round_trips", "win_rate_pct", "exposure_pct", "buy_and_hold_return_pct")
# Averages of the «average» row: decimal digits of each key (Sharpe to 3 as in the metrics).
MULTI_AVG_DIGITS = {"total_return_pct": 2, "cagr_pct": 2, "sharpe_ratio": 3, "max_drawdown_pct": 2,
                    "num_trades": 2, "win_rate_pct": 2, "exposure_pct": 2, "buy_and_hold_return_pct": 2}
BH_DIGITS = {"total_return_pct": 2, "cagr_pct": 2, "annual_volatility_pct": 2, "sharpe_ratio": 3,
             "max_drawdown_pct": 2}
GAP_ROW_KEYS = ("days", "start", "end", "baseline", "rows", "events")
MULTI_UNEXPECTED_ERROR = "unexpected error while loading or computing this symbol"
MULTI_NOTE = ("simple average of the successful rows: each symbol has its own period, its own data and its own "
                            "Buy & Hold; the average is not a portfolio. Rows with simulated data (mock) are left out "
                            "of the average if at least one symbol has real data")

FITNESS_INTERVAL_TEXT = ("The fitness study needs daily or shorter candles, received interval={interval}: "
                         "choose interval=1d.")
GAP_THRESHOLDS = research.GAP_THRESHOLDS_DEFAULT        # fixed: no option in the query
GAP_DAILY_TEXT = ("The gap study only applies to daily candles (interval=1d), received interval={interval}: "
                                    "entry is at the open and exit at the close of the same day")
GAP_NOTE = ("figures to verify, not to use; fixed thresholds; open → close of the same day with the backtest's costs. "
                        "“pooled” combines the symbols with real data (simulated series are left out if there are "
                        "real ones)")

_INT = re.compile(r"[+-]?[0-9]+")
_TRUE = {"true", "1", "yes", "on"}
_FALSE = {"false", "0", "no", "off"}


# ------------------------------------------------------------------ Reading the options
def _echo(text: str) -> str:
    """Received value for the messages: in quotes, cut to 40 characters with «…»."""
    return repr(text if len(text) <= _ECHO else text[:_ECHO] + "…")


def check_query(raw: dict) -> dict:
    """
    Names and repetitions of the parameters, the same for the API and the static site; returns one value per key.

    `raw` has one value per key or, for a repeated parameter, the list of values (the API
    builds it with `query_items`). Repeated with different values → error; with equal values that
    value applies. An unknown name that resembles a backtest parameter or a study
    option (capitals, hyphens, singular/plural, one letter more or less) → error with
    the suggestion. The other unknown names are ignored, as in /api/backtest (the dashboard's
    anti-cache), and so are the options of another study.
    """
    flat = {}
    for key, value in raw.items():
        values = list(value) if isinstance(value, (list, tuple)) else [value]
        texts = [None if v is None else str(v) for v in values]
        if len(set(texts)) > 1:
            shown = ", ".join("None" if t is None else _echo(t) for t in dict.fromkeys(texts))
            raise ValueError(f"Parameter {_echo(str(key))} repeated with different values ({shown}): give only one.")
        flat[key] = values[-1] if values else None
    for key in flat:
        if key in _KNOWN:
            continue
        name = str(key).strip().lower().replace("-", "_")
        if name in _BACKTEST_ONLY:          # also ATR_WINDOW or atr-window: ignored as before (1cd0334)
            continue
        hint = name if name in _KNOWN else next(iter(difflib.get_close_matches(name, _KNOWN, n=1, cutoff=0.8)), None)
        if hint is not None:
            raise ValueError(f"Unknown parameter {_echo(str(key))}: maybe {hint!r}?")
    return flat


def check_study_strategy(study: str, params, query: dict | None = None) -> None:
    """
    Training/test (`holdout`) and grid (`grid`) try moving-average pairs: with parameters of another
    strategy ValueError STUDY_MA_ONLY_TEXT (422 in the API, before the study's options). The other studies
    accept every strategy. The exception is the holdout with `strategies` in the query (`query` is the raw
    query): it chooses among the listed strategies, and `params` only gives the common fields (capital, costs, exits).
    """
    label = _MA_ONLY_LABELS.get(study)
    asked = (query or {}).get("strategies")
    asked = asked[-1] if isinstance(asked, (list, tuple)) and asked else asked
    if study == "holdout" and asked not in (None, ""):
        return
    if label is not None and type(params) is not StrategyParams:
        name = strategy_from_params(params).name
        raise ValueError(STUDY_MA_ONLY_TEXT.format(label=label, strategy=name))


def query_items(items) -> dict:
    """(name, value) pairs of the query (`request.query_params.multi_items()`) → dictionary for `check_query`."""
    out: dict = {}
    for key, value in items:
        out.setdefault(key, []).append(value)
    return {k: v[0] if len(v) == 1 else v for k, v in out.items()}


def _text(raw: dict, name: str) -> str | None:
    """Value of the option as text without spaces at the edges; None if missing. Over 300 characters: error."""
    value = raw.get(name)
    if value is None:
        return None
    text = str(value).strip()
    if len(text) > MAX_TEXT:
        raise ValueError(f"{name}: value too long ({len(text)} characters, at most {MAX_TEXT})")
    return text


def _float(raw: dict, name: str, default: float, lo: float, hi: float) -> float:
    text = _text(raw, name)
    if text is None:
        return default
    try:
        value = float(text)
    except ValueError:
        value = math.nan
    if not (math.isfinite(value) and lo <= value <= hi):
        raise ValueError(f"{name} must be a number between {lo:g} and {hi:g}, received {_echo(text)}")
    return value


def _int(raw: dict, name: str, default: int, lo: int, hi: int) -> int:
    text = _text(raw, name)
    if text is None:
        return default
    if not _INT.fullmatch(text) or not lo <= int(text) <= hi:
        raise ValueError(f"{name} must be an integer between {lo} and {hi}, received {_echo(text)}")
    return int(text)


def _choice(raw: dict, name: str, default: str | None, choices: tuple[str, ...]) -> str | None:
    text = _text(raw, name)
    if text is None:
        return default
    if text not in choices:
        raise ValueError(f"{name} must be one of {', '.join(choices)}, received {_echo(text)}")
    return text


def _bool(raw: dict, name: str, default: bool) -> bool:
    if isinstance(raw.get(name), bool):
        return raw[name]
    text = _text(raw, name)
    if text is None:
        return default
    if text.lower() in _TRUE:
        return True
    if text.lower() in _FALSE:
        return False
    raise ValueError(f"{name} must be true or false, received {_echo(text)}")


def _int_list(raw: dict, name: str, default: tuple[int, ...], lo: int, hi: int,
              max_len: int | None) -> tuple[int, ...]:
    """Integers separated by commas, each in [lo, hi], without repetitions, at most `max_len` (None: no limit)."""
    text = _text(raw, name)
    if text is None:
        return default
    parts = [p.strip() for p in text.split(",")]
    if not text or any(not _INT.fullmatch(p) for p in parts):
        raise ValueError(f"{name}: integers separated by commas, received {_echo(text)}")
    values = tuple(int(p) for p in parts)
    if max_len is not None and len(values) > max_len:
        raise ValueError(f"{name}: at most {max_len} values, received {len(values)}")
    if any(not lo <= v <= hi for v in values):
        raise ValueError(f"{name}: each value must be between {lo} and {hi}, received {_echo(text)}")
    if len(set(values)) != len(values):
        raise ValueError(f"{name} must not have repetitions, received {_echo(text)}")
    return values


def _strategy_names(raw: dict) -> list[str] | None:
    """`strategies`: 1 to 4 registered names, separated by commas, without repetitions; None if missing."""
    text = _text(raw, "strategies")
    if text is None:
        return None
    names = [p.strip() for p in text.split(",")]
    if not text or any(not n for n in names):
        raise ValueError(f"strategies: names separated by commas, received {_echo(text)}")
    if len(names) > MAX_STRATEGIES:
        raise ValueError(f"strategies: at most {MAX_STRATEGIES} names, received {len(names)}")
    if len(set(names)) != len(names):
        raise ValueError(f"strategies must not have repetitions, received {_echo(text)}")
    valid = strategy_names()
    for name in names:
        if name not in valid:
            raise ValueError(f"strategies must be one of {list(valid)}, received {_echo(name)}")
    return names


def parse_holdout_options(raw: dict) -> dict:
    """
    Options of /api/backtest/holdout: `method` (grid or genetic, default grid),
    `train_frac` (0.5–0.9, default 0.7), `objective` (jesse, sharpe or total_return;
    default jesse), `degrade_threshold` (0–1, default 0.5), `short_windows` and
    `long_windows` (integers separated by commas; defaults 5,10,20,30,50 and
    50,100,150,200).

    With grid the candidates are the pairs with short < long, in the order of the lists (on
    equal scores the first wins): at least 1, at most 40; `seed` is ignored.
    With genetic the lists give the search's ranges (from the minimum to the maximum of
    each, narrowed to the pairs that can be valid: short up to max long
    − 1, long from min short + 1; no limit on the number of pairs), min
    short < max long is needed and `seed` (0 – 2**32 − 1, default 12345) fixes the search.

    `strategies` (grid only): 1 to 4 names of registered strategies, separated by commas and without
    repetitions. Candidates in the order of the names: for `moving_average_crossover` the pairs as above, for every
    other one a single combination with its default parameters; every candidate has the `strategy` key.
    At most 40 in total. Without `strategies` only the moving averages are tried, as always.

    `min_round_trips` (integer 0–500, default 0 = off): minimum closed trades on the training to be
    eligible; the response has `min_round_trips` only if it is > 0.

    `select` (score or eb, default score): with eb the best is the one with the average return per trade
    corrected with Empirical Bayes (on the training only); the response has `select` and `eb` only with eb.
    """
    method = _choice(raw, "method", "grid", METHODS)
    genetic = method == "genetic"
    names = _strategy_names(raw)
    if names is not None and genetic:
        raise ValueError(STRATEGIES_GENETIC_TEXT)
    limit = None if genetic else MAX_CANDIDATES
    shorts = _int_list(raw, "short_windows", SHORT_WINDOWS_DEFAULT, *SHORT_WINDOW_RANGE, limit)
    longs = _int_list(raw, "long_windows", LONG_WINDOWS_DEFAULT, *LONG_WINDOW_RANGE, limit)
    if genetic:
        if min(shorts) >= max(longs):
            raise ValueError(research.NO_GENETIC_COMBINATION)
        candidates: list[dict] = []
        # Only values that can be in a valid pair: short up to max long − 1, long from
        # minimum short + 1. With unbalanced lists (e.g. 399,400 and 2,400) the min–max space would be almost
        # all short >= long and the search might find no valid pair.
        space = {"short_window": (min(shorts), min(max(shorts), max(longs) - 1)),
                 "long_window": (max(min(longs), min(shorts) + 1), max(longs))}
        extra = {"seed": _int(raw, "seed", HOLDOUT_SEED_DEFAULT, 0, 2**32 - 1), "space": space}
    elif names is None:
        candidates = [{"short_window": s, "long_window": lw} for s in shorts for lw in longs if s < lw]
        if not candidates:
            raise ValueError("No candidate: at least one pair with short window < long is required "
                                                          "(short_windows and long_windows).")
        if len(candidates) > MAX_CANDIDATES:
            raise ValueError(f"Too many candidates: {len(candidates)} pairs with short < long, at most "
                                                          f"{MAX_CANDIDATES}; reduce short_windows or long_windows.")
        extra = {}
    else:
        pairs = [{"short_window": s, "long_window": lw} for s in shorts for lw in longs if s < lw]
        if DEFAULT_STRATEGY in names and not pairs:
            raise ValueError("No candidate: at least one pair with short window < long is required "
                             "(short_windows and long_windows).")
        candidates = [{"strategy": name, **pair} for name in names
                      for pair in (pairs if name == DEFAULT_STRATEGY else [{}])]
        if len(candidates) > MAX_CANDIDATES:
            raise ValueError(f"Too many candidates: {len(candidates)} (pairs with short < long and other strategies), "
                             f"at most {MAX_CANDIDATES}; reduce short_windows, long_windows or strategies.")
        extra = {"strategies": names}
    return {
        "method": method,
        **extra,
        "train_frac": _float(raw, "train_frac", TRAIN_FRAC_DEFAULT, TRAIN_FRAC_MIN, TRAIN_FRAC_MAX),
        "objective": _choice(raw, "objective", "jesse", OBJECTIVES),
        "degrade_threshold": _float(raw, "degrade_threshold", DEGRADE_THRESHOLD_DEFAULT, 0.0, 1.0),
        "min_round_trips": _int(raw, "min_round_trips", 0, *MIN_ROUND_TRIPS_RANGE),
        "select": _choice(raw, "select", "score", SELECTS),
        "candidates": candidates,
    }


def parse_mc_options(raw: dict) -> dict:
    """
    Options of /api/backtest/monte-carlo: `n` (1–2000, default 1000), `seed`
    (0 – 2**32 − 1, default 12345), `method` (shuffle or bootstrap, default
    shuffle), `bands` (true/false, also 1/0, yes/no, on/off; default true).
    """
    return {
        "n": _int(raw, "n", MC_N_DEFAULT, 1, MC_N_MAX),
        "seed": _int(raw, "seed", MC_SEED_DEFAULT, 0, 2**32 - 1),
        "method": _choice(raw, "method", "shuffle", MC_METHODS),
        "bands": _bool(raw, "bands", MC_BANDS_DEFAULT),
    }


def parse_signal_options(raw: dict) -> dict:
    """
    Options of /api/backtest/signal-study: `horizons` (integers separated by commas,
    at most 5, each between 1 and 250, without repetitions; default 1,5,20) and
    `entry` (close or next_open). Without `entry` it is None: the study uses the backtest's
    execution rule (`execution`).
    """
    return {
        "horizons": _int_list(raw, "horizons", HORIZONS_DEFAULT, 1, MAX_HORIZON, MAX_HORIZONS),
        "entry": _choice(raw, "entry", None, ENTRIES),
    }


def parse_grid_options(raw: dict) -> dict:
    """
    Options of /api/backtest/grid: `short_windows` and `long_windows` (integers separated by commas;
    defaults 5,10,20,30,50 and 50,100,150,200) and `metric` (sharpe, total_return, cagr or
    max_drawdown; default sharpe), the cell's value and the criterion of the best. The
    cells are the pairs with short < long, in the order of the lists: at least 1, at most 400.
    """
    # No limit on the number of values: with 300 characters a list has about 100, and the limit that
    # matters is the cells' (400).
    shorts = _int_list(raw, "short_windows", SHORT_WINDOWS_DEFAULT, *SHORT_WINDOW_RANGE, None)
    longs = _int_list(raw, "long_windows", LONG_WINDOWS_DEFAULT, *LONG_WINDOW_RANGE, None)
    pairs = [(s, lw) for s in shorts for lw in longs if s < lw]
    if not pairs:
        raise ValueError("No cell: at least one pair with short window < long is required "
                                                  "(short_windows and long_windows).")
    if len(pairs) > GRID_MAX_CELLS:
        raise ValueError(f"Too many cells: {len(pairs)} pairs with short < long, at most {GRID_MAX_CELLS}; "
                                                  f"reduce short_windows or long_windows.")
    return {"short_windows": shorts, "long_windows": longs, "pairs": pairs,
            "metric": _choice(raw, "metric", "sharpe", tuple(GRID_METRICS))}


def parse_multi_options(raw: dict) -> dict:
    """
    Options of /api/backtest/multi: `symbols`, 1 to 6 symbols separated by commas (required),
    each 1 to 20 characters among letters, digits and ^ = . - (without «..»; the rule of
    `static_api.snapshot_name`) without spaces at the edges, without repetitions (upper and lower case
    are the same symbol). The symbols stay as written (spaces removed) to load the data, like
    `symbol` of /api/backtest; in the response they are in uppercase.
    """
    # `dataset` fixes the data of one symbol only: first the format, like the API, then the rejection.
    from web.report import DATASET_MULTI_TEXT, parse_dataset

    if parse_dataset(raw.get("dataset")) is not None:
        raise ValueError(DATASET_MULTI_TEXT)
    text = _text(raw, "symbols")
    if not text:
        raise ValueError(f"symbols: give 1 to {MULTI_MAX_SYMBOLS} symbols separated by commas (e.g. SPY,QQQ)")
    parts = [p.strip() for p in text.split(",")]
    if any(not p for p in parts):
        raise ValueError(f"symbols: symbols separated by commas, no empty entries, received {_echo(text)}")
    if len(parts) > MULTI_MAX_SYMBOLS:
        raise ValueError(f"symbols: at most {MULTI_MAX_SYMBOLS} symbols, received {len(parts)}")
    # Same rule as the static site's snapshot names (local import: `web` is not a module-level import
    # of studies), so the API and the site accept the same symbols.
    from web.static_api import snapshot_name

    for part in parts:
        try:
            snapshot_name(part)
        except ValueError:
            raise ValueError(f"symbols: invalid symbol {_echo(part)}: 1 to 20 characters among letters, "
                                                          f"digits and ^ = . - (no ..)") from None
    upper = [p.upper() for p in parts]
    if len(set(upper)) != len(upper):
        raise ValueError(f"symbols must not have repetitions, received {_echo(text)}")
    return {"symbols": tuple(parts)}


def check_gap_interval(interval: str) -> None:
    """The gap study only applies to daily candles: otherwise ValueError GAP_DAILY_TEXT (422 in the API)."""
    if interval != "1d":
        raise ValueError(GAP_DAILY_TEXT.format(interval=_echo(str(interval))))


def parse_gap_options(raw: dict) -> dict:
    """
    Options of /api/backtest/gap-study: `symbols` as in `parse_multi_options` (1 to 6 symbols, same rules and
    same messages) but optional: without it, or empty, `symbols` is None (the caller uses the backtest's
    `symbol`). `dataset` does not apply (same 422 as `multi`). The thresholds are fixed and cannot be chosen.
    """
    text = _text(raw, "symbols")
    if text:
        return parse_multi_options(raw)
    from web.report import DATASET_MULTI_TEXT, parse_dataset

    if parse_dataset(raw.get("dataset")) is not None:
        raise ValueError(DATASET_MULTI_TEXT)
    return {"symbols": None}


# --------------------------------------------------------------------- Clean JSON
def plain(obj):
    """
    JSON copy with plain Python types only: np.int64 → int, np.float64 → float,
    np.bool_ → bool, tuple → list, Timestamp → ISO text; non-finite floats → None
    (JSON does not allow them). An unknown type is an error, not a silent value.
    """
    if obj is None or isinstance(obj, (bool, str)):
        return obj
    if isinstance(obj, np.bool_):
        return bool(obj)
    if isinstance(obj, (int, np.integer)):
        return int(obj)
    if isinstance(obj, (float, np.floating)):
        value = float(obj)
        return value if math.isfinite(value) else None
    if isinstance(obj, dict):
        return {str(k): plain(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [plain(v) for v in obj]
    if isinstance(obj, pd.Timestamp):
        return obj.isoformat()
    raise TypeError(f"Value not serializable in the study: {type(obj).__name__}")


# ------------------------------------------------------------------------ Studies
def run_holdout(params: StrategyParams, data: pd.DataFrame, bars_per_year: int | None, options: dict) -> dict:
    """
    `research.holdout_validation` with the options' candidates (grid) or with the genetic search
    in the options' space (16 individuals × 10 generations, first 20 rows), plus
    `candidates_count` (grid candidates, valid combinations evaluated by the genetic search) and the note.
    """
    genetic = options.get("method", "grid") == "genetic"
    search = ({"method": "genetic", "space": options["space"], "seed": options["seed"],
               "population": GENETIC_POPULATION, "generations": GENETIC_GENERATIONS, "shown": GENETIC_SHOWN}
              if genetic else {"method": "grid"})
    out = research.holdout_validation(
        None if options.get("strategies") else MovingAverageCrossover, data, options["candidates"],
        train_frac=options["train_frac"], objective=options["objective"], base_params=params,
        degrade_threshold=options["degrade_threshold"], bars_per_year=bars_per_year,
        min_round_trips=options.get("min_round_trips", 0), select=options.get("select", "score"), **search,
    )
    out["candidates_count"] = out["genetic"]["valid"] if genetic else len(options["candidates"])
    out["note"] = HOLDOUT_NOTE
    return plain(out)


def run_monte_carlo(params: StrategyParams, data: pd.DataFrame, bars_per_year: int | None, options: dict) -> dict:
    """Backtest with `params`, then `research.monte_carlo` on its closed trades (exposure = share invested)."""
    result = strategy_from_params(params).backtest(data, bars_per_year=bars_per_year)
    out = research.monte_carlo(result.round_trips, n=options["n"], seed=options["seed"], method=options["method"],
                               exposure=params.position_size_pct / 100, bands=options["bands"])
    return plain(out)


def run_signal_study(params: StrategyParams, data: pd.DataFrame, bars_per_year: int | None, options: dict) -> dict:
    """
    `research.signal_study`; without `entry` the entry follows `params.execution` (close or next_open).
    The `events` list is limited to the last `MAX_EVENTS` (500): `events_total` counts them all,
    `events_truncated` says whether it is cut. The per-horizon statistics always use all the events.
    `confusion`: 2×2 table of `research.signal_confusion`, with the request's commission.
    """
    entry = options["entry"] or params.execution
    strategy = strategy_from_params(params)
    out = research.signal_study(strategy, data, horizons=options["horizons"], entry=entry)
    # 2×2 table: same horizons, threshold = the request's round-trip cost (fee_bps).
    out["confusion"] = research.signal_confusion(strategy, data, horizons=options["horizons"], fee_bps=params.fee_bps)
    total = len(out["events"])
    out["events"] = out["events"][max(total - MAX_EVENTS, 0):]   # the last MAX_EVENTS, in date order
    out["events_total"] = total
    out["events_truncated"] = total > MAX_EVENTS
    return plain(out)


def check_fitness_interval(interval: str) -> None:
    """The fitness study counts days: with weekly and monthly candles ValueError (422 in the API)."""
    if interval in ("1wk", "1mo"):
        raise ValueError(FITNESS_INTERVAL_TEXT.format(interval=interval))


def parse_fitness_options(raw: dict) -> dict:
    """/api/backtest/fitness-study has no options of its own."""
    return {}


def run_fitness_study(params: StrategyParams, data: pd.DataFrame, bars_per_year: int | None, options: dict) -> dict:
    """Vectorized backtest with `params`, then `fitness.fitness_study` on it."""
    result = strategy_from_params(params).backtest(data, bars_per_year=bars_per_year)
    held = result.signals["in_market"].to_numpy()[-len(result.equity_curve):]
    out = fitness.fitness_study(result.equity_curve, result.benchmark_curve, held, capital=params.initial_capital,
                                cost_bps=params.fee_bps + params.slippage_bps,
                                exposure=params.position_size_pct / 100)
    out["params"] = _params_echo(params)
    return plain(out)


def _params_echo(params: StrategyParams) -> dict:
    """Backtest parameters equal for all the cells or all the symbols (capital, costs, execution, exits)."""
    out = {k: getattr(params, k) for k in ("initial_capital", "fee_bps", "slippage_bps", "execution",
                                           "position_size_pct", "stop_loss_pct", "take_profit_pct",
                                           "trailing_pct")}
    if getattr(params, "trailing_channel_bars", None) is not None:     # the key is there only if set
        out["trailing_channel_bars"] = params.trailing_channel_bars
    return out


def _check_slow_grid(params: StrategyParams, cells: int, bars: int) -> None:
    """Share < 100% or exits on: one backtest per cell, so at most 40 cells and 800 000 cells × bars."""
    from strategy.quant_model import exit_levels

    if float(params.position_size_pct) == 100.0 and not exit_levels(params):
        return
    limit = max(1, min(GRID_SLOW_MAX_CELLS, GRID_SLOW_MAX_MATRIX // max(bars, 1)))
    if cells > limit:
        raise ValueError(
            f"Grid too slow: with position_size_pct other than 100 or with stop_loss_pct, take_profit_pct "
                        f"or trailing_pct every cell is a backtest of its own, so at most {limit} cells with {bars} bars "
                        f"(at most {GRID_SLOW_MAX_CELLS} cells and {GRID_SLOW_MAX_MATRIX} cells × bars); requested "
                        f"{cells} cells. Reduce short_windows or long_windows, or remove the share and the exits.")


def run_grid(params: StrategyParams, data: pd.DataFrame, bars_per_year: int | None, options: dict) -> dict:
    """
    In-sample SMA grid with `optimization.sma_grid_in_blocks`, that is
    `sma_grid_vectorized` in blocks of at most `GRID_MAX_MATRIX` elements: the same rules as the
    backtest (position at t = signal of t-1, `fee_bps` at every change, slippage, execution).
    All the cells are evaluated from the same beginning (`start`: end of the warm-up of the largest
    long window that fits in the data), and the Buy & Hold (`web.report.benchmark_metrics`) is computed
    over that same period and capital, with the entry commission. A cell whose long window
    would leave fewer than `GRID_MIN_BARS` (30) evaluated bars, or that does not fit in the data, has metrics and
    `value` null and does not move the common start; with no valid cell, ValueError. `best` is the cell with the highest `value`
    (on ties the first in the order of the lists wins): an in-sample choice, to be verified.
    """
    from dataclasses import replace

    from strategy.optimization import sma_grid_in_blocks, sma_grid_start
    # Local imports: `web` and `dataclasses` are not module-level imports of studies (Pyodide).
    from web.report import benchmark_metrics

    shorts, longs, metric = options["short_windows"], options["long_windows"], options["metric"]
    key = GRID_METRICS[metric]
    _check_slow_grid(params, len(options["pairs"]), len(data))
    # A long window almost as long as the data would leave few evaluated bars to all the cells (common start):
    # it stays out of the computation and its cells are null, like those beyond the data.
    max_long = len(data) - GRID_MIN_BARS + 1
    usable = [lw for lw in longs if lw <= max_long]
    if not any(s < lw for s in shorts for lw in usable):
        raise ValueError(f"No evaluable pair: with {len(data)} bars the long window can reach at most "
                                                  f"{max_long}, to have at least {GRID_MIN_BARS} evaluated bars.")
    start = sma_grid_start(data, shorts, usable)
    objective = "total_return" if metric == "total_return" else "sharpe"
    rows = {(r["parameters"]["short_window"], r["parameters"]["long_window"]): r
            for r in sma_grid_in_blocks(data, shorts, usable, params, objective, bars_per_year,
                                        max_matrix=GRID_MAX_MATRIX)}
    cells, best = [], None
    for s, lw in options["pairs"]:
        row = rows.get((s, lw))
        m = row["metrics"] if row else None
        cell = {"short_window": s, "long_window": lw, **{k: (m[k] if m else None) for k in GRID_CELL_METRICS},
                "sample_warning": row["sample_warning"] if row else None, "value": m[key] if m else None}
        cells.append(cell)
        if cell["value"] is not None and (best is None or cell["value"] > best["value"]):
            best = cell
    # Buy & Hold and period: the backtest of a cell evaluable from the same start (it does not depend on the cell).
    s0, l0 = next((s, lw) for s, lw in options["pairs"] if lw <= max_long)
    result = MovingAverageCrossover(replace(params, short_window=s0, long_window=l0)).backtest(
        data, bars_per_year=bars_per_year, start=start)
    m0 = result.metrics
    out = {
        "metric": metric, "metric_key": key,
        "short_windows": list(shorts), "long_windows": list(longs),
        "cells_count": len(cells), "evaluated_count": sum(c["value"] is not None for c in cells),
        "cells": cells, "best": dict(best) if best else None,
        "start": m0["start"], "end": m0["end"], "bars": m0["bars"], "bars_per_year": m0["bars_per_year"],
        "buy_and_hold": benchmark_metrics(result),
        "params": _params_echo(params),
        "note": GRID_NOTE,
    }
    return plain(out)


def _error_text(exc: Exception) -> str:
    """
    Text of a symbol's error in the (public) response: the message for a ValueError (insufficient data,
    invalid CSV: like the 422s); for the others only the type and a generic text, without
    `str(exc)`, which might contain paths or addresses. The detail goes in the server's log (`on_error`).
    """
    if isinstance(exc, ValueError):
        return str(exc)[:300]
    return f"{type(exc).__name__}: {MULTI_UNEXPECTED_ERROR}"


def _mean(values, digits: int):
    vals = [float(v) for v in values if v is not None]
    return round(sum(vals) / len(vals), digits) if vals else None


def run_multi(params: StrategyParams, options: dict, load, on_error=None) -> dict:
    """
    Same backtest on several symbols: one row per symbol, in the requested
    order, with the vectorized backtest's metrics (the same as /api/backtest for that symbol),
    its Buy & Hold (`buy_and_hold`, same period, capital and entry commission) and
    `excess_return_pct` (strategy − Buy & Hold, percentage points). `load(symbol)` returns
    (data, bars per year, source): the API takes it from Yahoo, the static site from the snapshots.
    A symbol that fails (data, network, insufficient data) has `error` and the other keys null, and
    does not stop the others. `data_warning` is true for a row on a simulated series (`mock`, requested or
    fallback), as in `web.report.backtest_assumptions`; `mock_count` counts them. `average` is the simple
    mean of the successful rows with real data; only if they are all simulated does it use them all
    (`mock_excluded` says how many it left out); null if no row succeeded.
    `on_error(symbol, exception)`, if present, is called inside the `except` for every error that is not a
    ValueError: the server uses it to record the traceback (`logger.exception`).
    """
    from web.report import benchmark_metrics

    rows = []
    for symbol in options["symbols"]:
        try:
            data, bpy, source = load(symbol)
            result = strategy_from_params(params).backtest(data, bars_per_year=bpy)
            m, bh = result.metrics, benchmark_metrics(result)
            row = {"symbol": symbol.upper(), "data_source": source, "data_warning": source == "mock", "error": None,
                   **{k: m[k] for k in MULTI_ROW_METRICS}, "buy_and_hold": bh,
                   "excess_return_pct": round(float(m["total_return_pct"]) - float(bh["total_return_pct"]), 2)}
        except Exception as exc:  # noqa: BLE001 — a symbol that fails does not stop the others
            if on_error is not None and not isinstance(exc, ValueError):
                on_error(symbol, exc)
            row = {"symbol": symbol.upper(), "data_source": None, "data_warning": None, "error": _error_text(exc),
                   **{k: None for k in MULTI_ROW_METRICS}, "buy_and_hold": None, "excess_return_pct": None}
        rows.append(row)
    ok = [r for r in rows if r["error"] is None]
    # Simulated series (mock, requested or fallback) next to real data: the row stays, with `data_warning`,
    # but an average between real and simulated data means nothing. If they are all simulated, the average uses them.
    averaged = [r for r in ok if not r["data_warning"]] or ok
    average = None
    if averaged:
        average = {"symbol": "average", "count": len(averaged), "mock_excluded": len(ok) - len(averaged),
                   **{k: _mean((r[k] for r in averaged), d) for k, d in MULTI_AVG_DIGITS.items()},
                   "buy_and_hold": {k: _mean((r["buy_and_hold"][k] for r in averaged), d)
                                    for k, d in BH_DIGITS.items()},
                   "excess_return_pct": _mean((r["excess_return_pct"] for r in averaged), 2)}
    out = {"symbols": [s.upper() for s in options["symbols"]], "rows": rows, "average": average,
           "failed_count": len(rows) - len(ok), "mock_count": sum(bool(r["data_warning"]) for r in ok),
           "params": _params_echo(params), "note": MULTI_NOTE}
    return plain(out)


def run_gap_study(params: StrategyParams, options: dict, load, on_error=None) -> dict:
    """
    Opening-gap study on several symbols: one row per symbol, in the requested order,
    with `research.gap_study` (thresholds GAP_THRESHOLDS, costs `fee_bps` and `slippage_bps` of `params`) and `pooled` with
    the events and baseline of all the symbols put together (`research.gap_pool`). `load(symbol)` and `on_error` as in
    `run_multi`. `data_warning` is true for a row on a simulated series (mock): `pooled` leaves it out if at least one
    row has real data (`mock_excluded`), otherwise it uses them all; null if no row succeeded.
    """
    fee, slip = params.fee_bps, params.slippage_bps
    rows, frames = [], []
    for symbol in options["symbols"]:
        try:
            data, _bpy, source = load(symbol)
            study = research.gap_study(data, GAP_THRESHOLDS, fee_bps=fee, slippage_bps=slip)
            row = {"symbol": symbol.upper(), "data_source": source, "data_warning": source == "mock", "error": None,
                   **{k: study[k] for k in GAP_ROW_KEYS}}
            frames.append((data, row["data_warning"]))
        except Exception as exc:  # noqa: BLE001 — a symbol that fails does not stop the others
            if on_error is not None and not isinstance(exc, ValueError):
                on_error(symbol, exc)
            row = {"symbol": symbol.upper(), "data_source": None, "data_warning": None, "error": _error_text(exc),
                   **{k: None for k in GAP_ROW_KEYS}}
        rows.append(row)
    ok = [r for r in rows if r["error"] is None]
    used = [d for d, warning in frames if not warning] or [d for d, _ in frames]
    pooled = None
    if used:
        pooled = {"count": len(used), "mock_excluded": len(ok) - len(used),
                  **research.gap_pool(used, GAP_THRESHOLDS, fee_bps=fee, slippage_bps=slip)}
    out = {"symbols": [s.upper() for s in options["symbols"]], "thresholds": list(GAP_THRESHOLDS),
           "fee_bps": fee, "slippage_bps": slip, "rows": rows, "pooled": pooled,
           "failed_count": len(rows) - len(ok), "mock_count": sum(bool(r["data_warning"]) for r in ok),
           "note": GAP_NOTE}
    return plain(out)


# ------------------------------------------------------------ Serverless site
def _static(params: dict, csv_text: str | None, parse, study, kind: str | None = None,
            check_interval=None) -> dict:
    """Like the endpoints: backtest parameters, then the study's options, then data (same order of the errors)."""
    from utils.data_fetcher import backtest_bars_per_year, check_bar_count
    from web.report import check_dataset, parse_dataset
    from web.static_api import load_data, parse_params

    # Like FastAPI for the backtest parameters: of a repeated parameter the last value applies.
    last = {k: (v[-1] if v else None) if isinstance(v, (list, tuple)) else v for k, v in params.items()}
    symbol, period, interval, strat = parse_params(last)
    dataset = parse_dataset(last.get("dataset"))           # after the parameters, like the API
    if kind is not None:
        check_study_strategy(kind, strat, params)          # before the options, like the API
    if check_interval is not None:
        check_interval(interval)
    options = parse(check_query(params))
    data, source = load_data(symbol, period, csv_text, interval)
    check_bar_count(len(data), period, interval)
    check_dataset(dataset, data, symbol.upper(), interval, period)
    bpy = backtest_bars_per_year(symbol, interval, source)
    out = study(strat, data, bpy, options)
    out.update({"symbol": symbol.upper(), "interval": interval, "period": period, "data_source": source})
    return out


def holdout(params: dict, csv_text: str | None) -> dict:
    """Like GET /api/backtest/holdout."""
    return _static(params, csv_text, parse_holdout_options, run_holdout, "holdout")


def monte_carlo(params: dict, csv_text: str | None) -> dict:
    """Like GET /api/backtest/monte-carlo."""
    return _static(params, csv_text, parse_mc_options, run_monte_carlo)


def signal_study(params: dict, csv_text: str | None) -> dict:
    """Like GET /api/backtest/signal-study."""
    return _static(params, csv_text, parse_signal_options, run_signal_study)


def grid(params: dict, csv_text: str | None) -> dict:
    """Like GET /api/backtest/grid."""
    return _static(params, csv_text, parse_grid_options, run_grid, "grid")


def fitness_study(params: dict, csv_text: str | None) -> dict:
    """Like GET /api/backtest/fitness-study."""
    return _static(params, csv_text, parse_fitness_options, run_fitness_study,
                   check_interval=check_fitness_interval)


def multi_symbols(params: dict) -> list[str]:
    """
    Symbols of `symbols` in uppercase, for the page that must load a snapshot for each one
    before calling `multi`. Same errors as `multi` for the option (ValueError).
    """
    return [s.upper() for s in parse_multi_options(check_query(params))["symbols"]]


def multi(params: dict, csv_texts: dict | None) -> dict:
    """
    Like GET /api/backtest/multi. `csv_texts` = {symbol: snapshot text or None}: case-insensitive
    keys; a symbol without a snapshot (or with non-daily candles)
    uses the mock series, like `static_api.backtest`, and declares it in `data_source`.
    """
    from utils.data_fetcher import backtest_bars_per_year, check_bar_count
    from web.report import parse_dataset
    from web.static_api import load_data, parse_params

    last = {k: (v[-1] if v else None) if isinstance(v, (list, tuple)) else v for k, v in params.items()}
    _, period, interval, strat = parse_params(last)
    parse_dataset(last.get("dataset"))                     # format first of all, like the API's BacktestRequest
    options = parse_multi_options(check_query(params))
    texts = {str(k).strip().upper(): v for k, v in dict(csv_texts or {}).items()}

    def load(symbol: str):
        data, source = load_data(symbol, period, texts.get(symbol.upper()), interval)
        check_bar_count(len(data), period, interval)
        return data, backtest_bars_per_year(symbol, interval, source), source

    out = run_multi(strat, options, load)
    out.update({"interval": interval, "period": period})
    return out


def gap_symbols(params: dict) -> list[str]:
    """
    Symbols of the gap study in uppercase, for the page that must load a snapshot for each one before
    calling `gap_study`: `symbols` if present, otherwise the backtest's `symbol`. Same errors as `gap_study`
    (non-daily candles, options).
    """
    from web.static_api import parse_params

    last = {k: (v[-1] if v else None) if isinstance(v, (list, tuple)) else v for k, v in params.items()}
    symbol, _period, interval, _strat = parse_params(last)
    check_gap_interval(interval)
    options = parse_gap_options(check_query(params))
    return [s.upper() for s in (options["symbols"] or (symbol,))]


def gap_study(params: dict, csv_texts: dict | None) -> dict:
    """
    Like GET /api/backtest/gap-study. `csv_texts` = {symbol: snapshot text or None}, like `multi`: a
    symbol without a snapshot uses the mock series and declares it in `data_source`.
    """
    from utils.data_fetcher import backtest_bars_per_year, check_bar_count
    from web.report import parse_dataset
    from web.static_api import load_data, parse_params

    last = {k: (v[-1] if v else None) if isinstance(v, (list, tuple)) else v for k, v in params.items()}
    symbol, period, interval, strat = parse_params(last)
    parse_dataset(last.get("dataset"))                     # format first of all, like the API's BacktestRequest
    check_gap_interval(interval)
    options = parse_gap_options(check_query(params))
    options = {"symbols": options["symbols"] or (symbol,)}
    texts = {str(k).strip().upper(): v for k, v in dict(csv_texts or {}).items()}

    def load(sym: str):
        data, source = load_data(sym, period, texts.get(sym.upper()), interval)
        check_bar_count(len(data), period, interval)
        return data, backtest_bars_per_year(sym, interval, source), source

    out = run_gap_study(strat, options, load)
    out.update({"interval": interval, "period": period})
    return out
