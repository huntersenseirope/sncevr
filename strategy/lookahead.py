"""
strategy/lookahead.py
=====================
Automatic look-ahead check by data truncation.

Idea taken from Freqtrade (`lookahead-analysis` and `recursive-analysis`), rewritten
from scratch for QTS's interface (`BaseStrategy.generate_signals`):

* `check_lookahead`: the value of a column at bar t must not change if
  the following bars are removed. For a reproducible sample of instants t the
  last row of `generate_signals(data[:t+1])` is compared with row t of the
  version computed on the whole series. Every difference is future data used
  in the past: `shift(-1)`, a centered average, a normalization done
  on the whole series.
* `check_recursive`: the last bars must not depend on where the history
  starts. The strategy is recomputed on `data[-L:]` for several lengths L and the tail is
  compared with that of the whole series. Here a difference is not look-ahead:
  it is a recursive indicator (exponential averages, signal state)
  that has not yet forgotten its starting point, so backtest and live bot
  can give different signals if they start from different histories.
* `assert_no_lookahead`: like `check_lookahead`, but raises `AssertionError`
  with a readable message. It is the form to use in tests.

The strategy always receives a copy of the data: if it modifies it in place it
does not touch the caller's data and cannot leave, from one call to the next,
columns already computed with the future. All the columns the
strategy returns are compared, including the input ones (a `close` or a `volume`
rewritten with future data is look-ahead just like an indicator).

Limits:
* `check_lookahead` is a sampling, not a proof (with
  `samples=len(data)` it checks all the useful bars); a 0/1 column like
  `signal` may coincide by chance, which is why all the columns are checked.
* The bars before `min_bars − 1` cannot be verified if the strategy
  rejects short series: there the truncated value cannot be computed.
* The strategy's internal state is not under control: a strategy that
  keeps results between calls (caches, attributes updated
  by `generate_signals`) may give consistent values even though it saw the future.
* The check concerns `generate_signals`; the backtest's one-bar delay
  (`signal.shift(1)`) stays covered by the tests of `tests/test_quant_model.py`.

Only pandas and NumPy: no network imports, it also works in Pyodide (pandas 3).
"""

from __future__ import annotations

import numbers

import numpy as np
import pandas as pd

# Columns every strategy must produce: they are always checked.
_REQUIRED = ("signal", "position")
# Histories with which `check_recursive` recomputes the tail (in bars).
DEFAULT_LENGTHS = (150, 250, 400)


class _Missing:
    """Placeholder for «missing column»: distinct from `None`, which is a legitimate value."""

    def __repr__(self) -> str:
        return "<missing column>"


_MISSING = _Missing()


# ================================================================ Support
def _name(strategy) -> str:
    return str(getattr(strategy, "name", type(strategy).__name__))


def _run(strategy, frame: pd.DataFrame, what: str) -> pd.DataFrame:
    """
    `generate_signals` on a COPY of `frame`. `ValueError` (insufficient data)
    passes through as is; any other error becomes a `RuntimeError` that says where (`what`).
    """
    try:
        out = strategy.generate_signals(frame.copy())
    except ValueError:
        raise
    except Exception as exc:
        raise RuntimeError(
            f"generate_signals of strategy {_name(strategy)!r} failed on {what}: "
                        f"{type(exc).__name__}: {exc}"
        ) from exc
    if len(out) != len(frame):
        raise ValueError(
            f"generate_signals must return one row for every bar: {len(out)} rows "
                        f"for {len(frame)} bars ({what})."
        )
    return out


def _columns_to_check(full: pd.DataFrame, columns) -> list:
    """
    The requested columns (even a single one, as a string), or `signal`, `position`
    and all the other columns the strategy returns, including the input ones.
    """
    if columns is not None:
        cols = [columns] if isinstance(columns, str) else list(columns)
        missing = [c for c in cols if c not in full.columns]
        if missing:
            raise ValueError(f"Columns not produced by the strategy: {missing}.")
        return cols
    missing = [c for c in _REQUIRED if c not in full.columns]
    if missing:
        raise ValueError(f"generate_signals must produce the columns {missing}.")
    return [*_REQUIRED, *(c for c in full.columns if c not in _REQUIRED)]


def _scalar(value):
    """NumPy scalar -> plain Python value, more readable in lists and messages."""
    return value.item() if isinstance(value, np.generic) else value


def _is_number(value) -> bool:
    return isinstance(value, (numbers.Number, np.number)) and not isinstance(value, complex)


def _same(a, b, rtol: float, atol: float) -> bool:
    """
    Equality with tolerance. NaN = NaN (and `None` = NaN); a NaN against a
    number is a difference; infinities are equal only to themselves.
    """
    a_na, b_na = bool(pd.isna(a)), bool(pd.isna(b))
    if a_na or b_na:
        return a_na and b_na
    if _is_number(a) and _is_number(b):
        a, b = float(a), float(b)
        if a == b:                      # includes infinities of the same sign
            return True
        if not (np.isfinite(a) and np.isfinite(b)):
            return False                # infinite against finite or against the opposite infinity
        return bool(abs(a - b) <= atol + rtol * abs(b))
    try:
        return bool(a == b)
    except (TypeError, ValueError):     # objects that cannot be compared
        return a is b


def _accepts(strategy, data: pd.DataFrame, n: int) -> bool:
    try:
        _run(strategy, data.iloc[:n], f"the first {n} bars")
    except ValueError:
        return False
    return True


def _min_bars(strategy, data: pd.DataFrame) -> int:
    """Like `min_bars`, already knowing that the strategy accepts the whole series."""
    lo, hi = 1, len(data)               # hi is always accepted
    while lo < hi:
        mid = (lo + hi) // 2
        if _accepts(strategy, data, mid):
            hi = mid
        else:
            lo = mid + 1
    return hi


def min_bars(strategy, data: pd.DataFrame) -> int:
    """
    Minimum number of initial bars of `data` that `generate_signals` accepts
    without raising `ValueError` (insufficient data).

    Binary search: it assumes that, if n bars suffice, n + 1 also suffice.
    Raises `ValueError` if the strategy rejects even the whole series.
    """
    if len(data) == 0 or not _accepts(strategy, data, len(data)):
        raise ValueError("The strategy does not accept the whole series: impossible to look for look-ahead.")
    return _min_bars(strategy, data)


# ============================================================== Look-ahead
def check_lookahead(
    strategy,
    data: pd.DataFrame,
    samples: int = 50,
    seed: int = 0,
    columns=None,
    rtol: float = 1e-9,
    atol: float = 1e-12,
) -> list[dict]:
    """
    Looks for look-ahead in `strategy.generate_signals` by truncating the data.

    For `samples` instants t (chosen with `seed`, so always the same for the same
    arguments) it compares `generate_signals(data[:t+1]).iloc[-1]` with
    `generate_signals(data).iloc[t]` on `signal`, `position` and every other
    returned column, including the input ones (or only on `columns`,
    a list or a name). NaN counts as equal to NaN; numbers are equal if
    |truncated − full| <= atol + rtol · |full|; an infinity is equal only
    to an infinity of the same sign. The strategy always works on copies:
    `data` is not modified.

    The t range from the first bar for which the strategy does not raise `ValueError`
    (always included in the sample, because it is the edge of the warm-up) to the
    second to last: on the last one the two series coincide and the comparison would say nothing.

    Returns an empty list if it finds no differences. Otherwise one element
    per difference, with the keys:
        t         -> position of the bar (0 = first bar)
        date      -> index label at that position
        column    -> column that differs
        truncated -> value computed without the following bars (`<missing
                     column>` if with fewer bars the column does not exist)
        full      -> value computed with the whole series

    A strategy error other than `ValueError` becomes a `RuntimeError`
    that indicates the bar t on which it happened.
    """
    if samples < 1:
        raise ValueError("samples must be at least 1.")
    data = data.copy()                              # from now on nobody touches the caller's data
    full = _run(strategy, data, "the whole series")
    cols = _columns_to_check(full, columns)

    first = _min_bars(strategy, data) - 1           # first computable t
    last = len(data) - 2                            # second-to-last bar
    if last < first:
        raise ValueError(
            f"Series too short: at least {first + 2} bars are needed to compare, received {len(data)}."
        )
    chosen = {first}
    others = np.arange(first + 1, last + 1)
    extra = min(samples - 1, len(others))
    if extra > 0:
        rng = np.random.default_rng(seed)
        chosen.update(int(t) for t in rng.choice(others, size=extra, replace=False))

    found: list[dict] = []
    for t in sorted(chosen):
        what = f"data[:t+1] with t={t} ({data.index[t]})"
        try:
            part = _run(strategy, data.iloc[: t + 1], what)
        except ValueError as exc:
            raise ValueError(
                f"The strategy {_name(strategy)!r} rejects {what} while accepting shorter series: {exc}"
            ) from exc
        for col in cols:
            # A column that disappears with less data also depends on the future.
            truncated = part[col].iloc[-1] if col in part.columns else _MISSING
            complete = full[col].iloc[t]
            if truncated is _MISSING or not _same(truncated, complete, rtol, atol):
                found.append({
                    "t": int(t),
                    "date": full.index[t],
                    "column": col,
                    "truncated": _scalar(truncated),
                    "full": _scalar(complete),
                })
    return found


def assert_no_lookahead(strategy, data: pd.DataFrame, **kw) -> None:
    """
    Raises `AssertionError` if `check_lookahead(strategy, data, **kw)` finds
    differences. The message says how many, in which columns, and shows the first ones.
    """
    found = check_lookahead(strategy, data, **kw)
    if not found:
        return
    name = _name(strategy)
    by_column: dict = {}
    for row in found:
        by_column[row["column"]] = by_column.get(row["column"], 0) + 1
    bars = len({row["t"] for row in found})
    lines = [
        f"Look-ahead in strategy {name!r}: {len(found)} differences over {bars} bars "
                "between truncated data and the whole series.",
        "Columns: " + ", ".join(f"{col} ({n})" for col, n in by_column.items()),
    ]
    shown = found[:8]
    for row in shown:
        lines.append(
            f"  t={row['t']} ({row['date']}) {row['column']}: "
                        f"truncated={row['truncated']!r}, full={row['full']!r}"
        )
    if len(found) > len(shown):
        lines.append(f"  ... and {len(found) - len(shown)} more.")
    raise AssertionError("\n".join(lines))


# ==================================================== Dependence on the history
def check_recursive(
    strategy,
    data: pd.DataFrame,
    lengths=DEFAULT_LENGTHS,
    tail: int = 50,
    columns=None,
    rtol: float = 1e-6,
    atol: float = 1e-12,
) -> list[dict]:
    """
    Measures how much the last `tail` bars depend on the start of the history.

    For each L in `lengths` it computes `generate_signals(data[-L:])` and compares
    its last `tail` bars with those of the whole series, on the same columns
    as `check_lookahead` and always on copies of the data. Lengths not smaller than `len(data)` are skipped
    (they would be the whole series); if none is left, or if one is shorter
    than `tail`, it raises `ValueError`, as the strategy does if L is not enough for it.

    Empty list = the tail is the same with every history. Otherwise one element
    per (length, column) pair that differs, with the keys:
        length       -> L, bars of the short history
        column       -> column that differs
        n_diff       -> tail bars that differ (out of `tail`)
        max_abs_diff -> maximum absolute difference (inf if a side is NaN or
                        infinite, or if the column is missing; NaN for non-numeric columns)
        max_rel_diff -> maximum of |short − full| / |full|
        date         -> bar of the largest absolute difference
        short, full  -> the two values at that bar (`short` is `<missing
                        column>` if with the short history the column does not exist)

    It is not look-ahead: it is the sign of recursive indicators (EMA, Wilder's RSI) or
    of a stateful signal. It serves to know how many bars of history to give the bot.
    """
    if tail < 1:
        raise ValueError("tail must be at least 1.")
    n = len(data)
    if tail > n:
        raise ValueError(f"tail ({tail}) exceeds the available bars ({n}).")
    usable = sorted({int(length) for length in lengths if int(length) < n})
    if not usable:
        raise ValueError(f"No length smaller than {n} bars: nothing to compare.")
    if usable[0] < tail:
        raise ValueError(f"Length {usable[0]} smaller than tail ({tail}).")

    data = data.copy()
    full = _run(strategy, data, "the whole series")
    cols = _columns_to_check(full, columns)
    ref = full.iloc[-tail:]

    found: list[dict] = []
    for length in usable:
        short = _run(strategy, data.iloc[-length:], f"the last {length} bars").iloc[-tail:]
        for col in cols:
            if col not in short.columns:
                found.append({
                    "length": length, "column": col, "n_diff": tail,
                    "max_abs_diff": float("inf"), "max_rel_diff": float("inf"),
                    "date": ref.index[0], "short": _MISSING, "full": _scalar(ref[col].iloc[0]),
                })
                continue
            a, b = short[col], ref[col]
            diff_mask = np.array([not _same(x, y, rtol, atol) for x, y in zip(a, b)])
            if not diff_mask.any():
                continue
            numeric = pd.api.types.is_numeric_dtype(a) and pd.api.types.is_numeric_dtype(b)
            if numeric:
                x, y = a.to_numpy(dtype=float), b.to_numpy(dtype=float)
                with np.errstate(divide="ignore", invalid="ignore"):
                    abs_diff = np.abs(x - y)
                    rel_diff = abs_diff / np.abs(y)
                # NaN on one side only, or different infinities (inf − inf = NaN): difference
                # not measurable, the worst. Where the values are equal it is zeroed below.
                abs_diff = np.where(np.isnan(abs_diff), np.inf, abs_diff)
                rel_diff = np.where(np.isnan(rel_diff), np.inf, rel_diff)
                abs_diff = np.where(diff_mask, abs_diff, 0.0)
                rel_diff = np.where(diff_mask, rel_diff, 0.0)
                worst = int(np.argmax(abs_diff))
                max_abs, max_rel = float(abs_diff.max()), float(rel_diff.max())
            else:
                worst = int(np.argmax(diff_mask))
                max_abs = max_rel = float("nan")
            found.append({
                "length": length,
                "column": col,
                "n_diff": int(diff_mask.sum()),
                "max_abs_diff": max_abs,
                "max_rel_diff": max_rel,
                "date": ref.index[worst],
                "short": _scalar(a.iloc[worst]),
                "full": _scalar(b.iloc[worst]),
            })
    return found
