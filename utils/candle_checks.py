# free signals: https://194-242-56-10.sslip.io/m/gh
"""
utils/candle_checks.py
======================
OHLCV candle quality: a pure function, with no network,
`config` or FastAPI, so it runs the same in the bot (server) and on the serverless site (Pyodide, pandas 3).

`validate_ohlcv(data, interval, market)` returns a JSON dictionary:

    {
      "ok": bool,                    # False if there is at least one error (not for warnings alone)
      "bars": int,                   # candles checked
      "interval": str, "market": str,
      "gaps": int | None,            # unexpected breaks between two candles (None: not checked)
      "nonpositive_prices": int,     # candles with open/high/low/close ≤ 0 or non-numeric
      "high_below_low": int,         # candles with high < low
      "zero_volume": int | None,     # candles with volume 0 (None: column missing or forex)
      "last_bad_bar": str | None,    # last candle with an error (ISO)
      "errors": [str],               # prices ≤ 0 or non-numeric, high < low
      "warnings": [str],             # gaps, zero volume
      "calendar": {"name", "label", "holidays_through"},   # see utils/market_calendar.py
      "suspicious_bars": int | None,       # anomalous candles (None: 1d or longer, not checked)
      "last_suspicious_bar": str | None,   # last anomalous candle (ISO)
    }

`validate_ohlcv(data, interval, market, symbol=None)`; with `symbol` and a known
calendar (`utils.market_calendar.exchange_for`) intraday and daily gaps are counted with the exchange's
sessions (lunch breaks, nights, weekends, holidays and half days are not gaps). In addition
`recent_gaps(data, interval, market, symbol=None, window_minutes=60)` counts the gaps of the last hour before
the last candle (shape in the docstring of `utils/market_calendar.py`).

Errors and warnings:

* **errors** (`ok` = False): prices ≤ 0 or NaN, high < low. They are wrong data: with
  `DATA_QUALITY_BLOCK=true` the bot suspends orders.
* **warnings**: gaps in the series and zero volume. They are not necessarily wrong data (a
  trading halt, Yahoo giving volume 0 on the last crypto candle). In the bot
  only *recent* gaps (`recent_gaps`) suspend new BUYs, and only with `DATA_QUALITY_BLOCK=true`.

Gaps with the exchange calendar (`symbol` given, `utils.market_calendar`; dates inside the tables):

* intraday: a gap if the open-market minutes between two candles exceed 1.5 times the interval. A
  candle outside the session counts zero minutes (extra candles, like the 24/7 mock or auctions, are never
  gaps); lunch breaks, nights, weekends, holidays and half days are not gaps, a whole
  missing session or a gap inside the session is.
* daily: a gap if at least one expected session is missing between two candles (stricter than the generic rule).
* weekly and monthly: generic rule.
* outside the tables' years, after and before (Tokyo and Hong Kong before 2024, New York from 2007 to 2023):
  intraday weekday sessions with the lunch break and gaps only inside the same exchange day (unknown holidays and half
  days are not gaps, but a whole missing session is not seen either); daily with the
  generic rule.

Generic rule (no symbol, symbol without a calendar, futures, daily outside the tables), by
market (`market` as `strategy.metrics.infer_market`):

* `crypto` (24/7): every distance between two candles beyond 1.5 times the interval.
* `forex` (24/5): like crypto, but the weekend pause (from Friday, at most 3 days) is not.
* `stocks`: intraday only inside the same day (the night and the weekend are normal);
  daily beyond 4 calendar days (weekend plus a holiday); weekly beyond 10.
* `1mo` and `3mo`: gaps not checked (`gaps` = None).

Anomalous candles (`suspicious_bars`): intraday only (candles shorter than a day). A candle is suspicious if its
close is farther from the median of the closes of the previous 20 candles than 8 times the MAD of those same candles (minimum
MAD 0.1% of the median) and is just as far from the previous close: a real jump that stays flags only the
first candle. It uses only previous candles (no look-ahead); the first 20 candles are never suspicious. Information
and warning only: it changes neither `ok` nor `errors`.
"""

from __future__ import annotations

import re

import numpy as np
import pandas as pd

try:   # exchange calendars; without the module (site built without it) the generic rule applies
    from utils import market_calendar as _mc
except ImportError:      # pragma: no cover - only on a serverless site built without the module
    _mc = None

MARKETS = ("crypto", "forex", "stocks")
REPORT_KEYS = ("ok", "bars", "interval", "market", "gaps", "nonpositive_prices", "high_below_low", "zero_volume",
               "last_bad_bar", "errors", "warnings", "calendar", "suspicious_bars", "last_suspicious_bar")
GENERIC_CALENDAR = {"name": None, "label": "generic rule", "holidays_through": None}
RECENT_WINDOW_MINUTES = 60
PRICE_COLUMNS = ("open", "high", "low", "close")
GAP_FACTOR = 1.5
# Anomalous candle: close farther than K times the MAD from the median of the previous WINDOW candles.
SUSPICIOUS_WINDOW = 20
SUSPICIOUS_K = 8
SUSPICIOUS_MAD_FLOOR = 0.001      # minimum MAD: 0.1% of the median (flat series)
IEX_SOURCE = "alpaca-iex"         # = utils.data_fetcher.ALPACA_SOURCE (a test compares them): source with IEX's gaps

_UNITS = {"m": "min", "h": "h", "d": "D", "wk": "W"}


def _step(interval: str) -> pd.Timedelta | None:
    """Duration of a candle for the gaps; None for months and quarters (variable duration)."""
    m = re.fullmatch(r"(\d+)(m|h|d|wk|mo)", str(interval or "").strip())
    if m is None:
        raise ValueError(f"Invalid interval for the candle check: {interval!r}")
    n, unit = int(m.group(1)), m.group(2)
    if unit == "mo" or n <= 0:
        return None
    return pd.Timedelta(n * (7 if unit == "wk" else 1), "D" if unit == "wk" else _UNITS[unit])


def _generic_gap_mask(index: pd.DatetimeIndex, step: pd.Timedelta, market: str) -> np.ndarray:
    """Generic rule (no exchange calendar): True where candle i (i ≥ 1) arrives after a gap."""
    if len(index) < 2:
        return np.zeros(len(index), dtype=bool)
    prev, cur = index[:-1], index[1:]
    diff = cur - prev
    day = pd.Timedelta(days=1)
    if market == "stocks":
        if step < day:
            same_day = np.asarray(prev.normalize() == cur.normalize())
            gap = np.asarray(diff > step * GAP_FACTOR) & same_day
        elif step < pd.Timedelta(days=7):
            gap = np.asarray(diff > pd.Timedelta(days=4) + (step - day))
        else:
            gap = np.asarray(diff > pd.Timedelta(days=10))
    elif market == "forex":
        if step < day:
            weekend = np.asarray(prev.dayofweek >= 4) & np.asarray(diff <= pd.Timedelta(days=3))
            gap = np.asarray(diff > step * GAP_FACTOR) & ~weekend
        elif step < pd.Timedelta(days=7):
            gap = np.asarray(diff > pd.Timedelta(days=4) + (step - day))
        else:
            gap = np.asarray(diff > pd.Timedelta(days=10))
    else:
        gap = np.asarray(diff > step * GAP_FACTOR)
    return np.concatenate([[False], gap])


def _calendar_for(symbol, step: pd.Timedelta | None) -> str | None:
    """Exchange calendar of the symbol for intraday and daily gaps; None: generic rule."""
    if _mc is None or symbol is None or step is None or step > pd.Timedelta(days=1):
        return None
    return _mc.exchange_for(symbol)


def _calendar_info(exchange: str | None) -> dict:
    return dict(GENERIC_CALENDAR) if exchange is None or _mc is None else _mc.calendar_info(exchange)


def _naive_utc(index: pd.DatetimeIndex) -> pd.DatetimeIndex:
    return index.tz_convert("UTC").tz_localize(None) if index.tz is not None else index


def _analyze(idx: pd.DatetimeIndex, step: pd.Timedelta, market: str, exchange: str | None):
    """(gaps, ordinals or None): generic rule and, where the calendar covers the pair, the sessions' one."""
    gaps = _generic_gap_mask(idx, step, market)
    if exchange is None or exchange == "24/7" or len(idx) < 2:
        return gaps, None
    ns = np.asarray(idx, dtype="datetime64[ns]").view("int64")
    step_ns = int(step.value)
    if step < pd.Timedelta(days=1):
        ords = _mc.session_ordinals(ns, exchange, "intraday", step_ns)
        cal = np.diff(ords.values) > int(step_ns * GAP_FACTOR)
        covered = ords.covered[1:] & ords.covered[:-1]
        # Outside the tables (weekday sessions without holidays): only gaps inside the same exchange day,
        # so an unknown holiday or half day does not become a gap (or a false block).
        known = ords.known[1:] & ords.known[:-1] & ~covered
        same_day = ords.day[1:] == ords.day[:-1]
        gaps[1:] = np.where(covered, cal, np.where(known, cal & same_day, gaps[1:]))
    else:
        ords = _mc.session_ordinals(ns, exchange, "daily")
        cal = ords.missing_sessions() > 0
        covered = ords.covered[1:] & ords.covered[:-1]
        gaps[1:] = np.where(covered, cal, gaps[1:])
    return gaps, ords


def gap_positions(data: pd.DataFrame, interval: str, market: str, symbol=None) -> np.ndarray:
    """Positions (index of the arriving candle) of the gaps that `validate_ohlcv` counts."""
    step = _step(interval)
    if step is None or not isinstance(data.index, pd.DatetimeIndex) or len(data) < 2:
        return np.zeros(0, dtype="int64")
    idx = _naive_utc(data.index)
    gaps, _ = _analyze(idx, step, market, _calendar_for(symbol, step))
    return np.flatnonzero(gaps)


def recent_gaps(data: pd.DataFrame, interval: str, market: str, symbol=None,
                window_minutes: int = RECENT_WINDOW_MINUTES) -> dict:
    """
    Gaps whose arriving candle falls in the last hour (`window_minutes`) before the data's last candle
    (shape in the docstring of `utils/market_calendar.py`). With an exchange calendar (forex included) the hour
    is measured in open-market minutes: at 09:35 in New York the window takes the last 55 minutes of the
    previous day, and the night is not a gap. With daily or longer candles the window is the last pair.
    The window starts from the data, not from the clock: deterministic and without look-ahead.
    """
    out = {"window_minutes": int(window_minutes), "since": None, "gaps": None, "last": None}
    step = _step(interval)
    if step is None or not isinstance(data.index, pd.DatetimeIndex):
        return out
    out["gaps"] = 0
    if len(data) < 2:
        return out
    idx = _naive_utc(data.index)
    exchange = _calendar_for(symbol, step)
    gaps, ords = _analyze(idx, step, market, exchange)
    n = len(idx)
    if step >= pd.Timedelta(days=1):
        window = np.zeros(n, dtype=bool)
        window[-1] = True
        out["since"] = _iso(idx[-2])
    elif ords is not None and (bool(ords.covered[-1]) or (len(ords.known) and bool(ords.known[-1]))):
        lo = int(ords.values[-1]) - int(window_minutes) * 60_000_000_000
        window = ords.values >= lo
        since = ords.to_ns(lo)
        out["since"] = _iso(pd.Timestamp(since)) if since is not None else None
    else:
        lo = idx[-1] - pd.Timedelta(minutes=int(window_minutes))
        window = np.asarray(idx >= lo)
        out["since"] = _iso(lo)
    hits = np.flatnonzero(gaps & window)
    out["gaps"] = int(len(hits))
    if len(hits):
        last = int(hits[-1])
        out["last"] = {"from": _iso(idx[last - 1]), "to": _iso(idx[last])}
    return out


def suspicious_bars(data: pd.DataFrame, window: int = SUSPICIOUS_WINDOW, k: float = SUSPICIOUS_K) -> np.ndarray:
    """
    Mask of the anomalous candles, uses only `close`. For each candle i ≥ `window`: `med` is the median of the
    closes i-window..i-1, `mad` the median of |close - med| over the same ones, threshold = k × max(mad, 0.1% of |med|). Suspicious
    if |close_i - med| and |close_i - close_(i-1)| exceed the threshold (the second condition flags only the first
    candle of a jump that stays). The first `window` candles and non-finite closes are False. Previous candles
    only: a candle's mask does not change when data is added after it.
    """
    close = pd.to_numeric(data["close"], errors="coerce").to_numpy(dtype="float64", na_value=np.nan)
    n = len(close)
    out = np.zeros(n, dtype=bool)
    if window < 1 or n <= window:
        return out
    prev = np.lib.stride_tricks.sliding_window_view(close, window)[: n - window]   # row j: close j..j+window-1
    med = np.median(prev, axis=1)
    mad = np.median(np.abs(prev - med[:, None]), axis=1)
    limit = k * np.maximum(mad, SUSPICIOUS_MAD_FLOOR * np.abs(med))
    cur = close[window:]
    with np.errstate(invalid="ignore"):
        hit = (np.abs(cur - med) > limit) & (np.abs(cur - close[window - 1: n - 1]) > limit)
    out[window:] = hit & np.isfinite(cur) & np.isfinite(limit)
    return out


def _n(count: int, one: str, many: str) -> str:
    """«1 candle», «2 candles»."""
    return f"{count} {one if count == 1 else many}"


def _iso(value) -> str:
    try:
        return pd.Timestamp(value).isoformat()
    except (TypeError, ValueError):
        return str(value)


def report_skeleton(interval: str, market: str) -> dict:
    """Quality dictionary without a check (`ok` None, counts None): for whoever could not check."""
    return {"ok": None, "bars": None, "interval": str(interval), "market": str(market), "gaps": None,
            "nonpositive_prices": None, "high_below_low": None, "zero_volume": None, "last_bad_bar": None,
            "errors": [], "warnings": [], "calendar": dict(GENERIC_CALENDAR),
            "suspicious_bars": None, "last_suspicious_bar": None}


def validate_ohlcv(data: pd.DataFrame, interval: str, market: str, symbol=None, source=None) -> dict:
    """
    Quality of the candles of `data` (see the module docstring). It does not modify `data`. With `symbol` the intraday
    and daily gaps follow the exchange calendar (`utils.market_calendar`), where the tables cover
    the dates; elsewhere, and without a symbol, the generic rule. With `source="alpaca-iex"` and intraday candles the
    gaps are counted the same (`gaps`) but the warning is «N minutes without trades on IEX»: IEX is a single exchange and does not have
    a candle for every minute of thinly traded stocks.
    """
    if market not in MARKETS:
        raise ValueError(f"Unknown market: {market!r} (expected: {', '.join(MARKETS)})")
    step = _step(interval)
    n = int(len(data))
    exchange = _calendar_for(symbol, step)
    out = {**report_skeleton(interval, market), "ok": True, "bars": n, "nonpositive_prices": 0,
           "high_below_low": 0, "calendar": _calendar_info(exchange)}
    if n == 0:
        return out
    index = data.index
    bad = np.zeros(n, dtype=bool)

    cols = [c for c in PRICE_COLUMNS if c in data.columns]
    if cols:
        prices = data[cols].apply(pd.to_numeric, errors="coerce").to_numpy(dtype="float64", na_value=np.nan)
        nonpos = ~(np.isfinite(prices) & (prices > 0))
        rows = nonpos.any(axis=1)
        out["nonpositive_prices"] = int(rows.sum())
        bad |= rows
        if out["nonpositive_prices"]:
            first = index[int(np.argmax(rows))]
            out["errors"].append(f"{_n(out['nonpositive_prices'], 'candle', 'candles')} with prices ≤ 0 or "
                                                                  f"non-numeric (first: {_iso(first)})")
    if "high" in data.columns and "low" in data.columns:
        high = pd.to_numeric(data["high"], errors="coerce").to_numpy(dtype="float64", na_value=np.nan)
        low = pd.to_numeric(data["low"], errors="coerce").to_numpy(dtype="float64", na_value=np.nan)
        hl = np.isfinite(high) & np.isfinite(low) & (high < low)
        out["high_below_low"] = int(hl.sum())
        bad |= hl
        if out["high_below_low"]:
            first = index[int(np.argmax(hl))]
            out["errors"].append(f"{_n(out['high_below_low'], 'candle', 'candles')} with high < low "
                                                                  f"(first: {_iso(first)})")
    if bad.any():
        out["ok"] = False
        out["last_bad_bar"] = _iso(index[int(np.flatnonzero(bad)[-1])])

    if step is not None and isinstance(index, pd.DatetimeIndex):
        idx = _naive_utc(index)
        gaps, _ = _analyze(idx, step, market, exchange)
        out["gaps"] = int(gaps.sum())
        if out["gaps"]:
            last = int(np.flatnonzero(gaps)[-1])
            if source == IEX_SOURCE and step < pd.Timedelta(days=1):
                missing = int(round(sum((idx[g] - idx[g - 1] - step).total_seconds()
                                        for g in np.flatnonzero(gaps)) / 60))
                out["warnings"].append(f"{_n(missing, 'minute', 'minutes')} without trades on IEX (latest from "
                                                                              f"{_iso(idx[last - 1])} to {_iso(idx[last])})")
            else:
                out["warnings"].append(f"{_n(out['gaps'], 'gap', 'gaps')} in the series (latest: from "
                                                                              f"{_iso(idx[last - 1])} to {_iso(idx[last])})")

    if step is not None and step < pd.Timedelta(days=1) and "close" in data.columns:
        sus = suspicious_bars(data)
        out["suspicious_bars"] = int(sus.sum())
        if out["suspicious_bars"]:
            out["last_suspicious_bar"] = _iso(index[int(np.flatnonzero(sus)[-1])])
            out["warnings"].append(f"{_n(out['suspicious_bars'], 'anomalous candle', 'anomalous candles')} (close far "
                                                                      f"from the median of the previous {SUSPICIOUS_WINDOW}; latest: "
                                                                      f"{out['last_suspicious_bar']})")

    if "volume" in data.columns and market != "forex":
        vol = pd.to_numeric(data["volume"], errors="coerce").to_numpy(dtype="float64", na_value=np.nan)
        zero = np.isfinite(vol) & (vol == 0)
        out["zero_volume"] = int(zero.sum())
        if out["zero_volume"]:
            out["warnings"].append(f"{_n(out['zero_volume'], 'candle', 'candles')} with volume 0")
    return out
