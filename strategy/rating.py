# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""
strategy/rating.py
==================
Technical consensus summary: 21 indicators vote +1
(buy), 0 (neutral) or −1 (sell) on the last closed candle; the balance of the votes gives
a label from «strong sell» to «strong buy». Plus the classic and Fibonacci pivot points
from the last closed daily candle.

Rules written from scratch, inspired by the public description of TradingView's «Technical Ratings»
(vote per indicator, average of the votes, thresholds for neutral and strong): no code
taken from TradingView or from libraries. Classic zones from the indicators' sources: RSI 30/70
(J. Welles Wilder, 1978), stochastic 20/80 (George Lane), CCI ±100 (Donald Lambert, 1980),
Williams %R −80/−20 (Larry Williams), MFI 20/80 (Gene Quong and Avrum Soudack), ADX above 20
as trend present (Wilder). Classic (floor trader) and Fibonacci pivots from the public
formulas. The indicators are those of `strategy/indicators.py`.

Voters (21, fixed order; `NaN` = not computable, excluded from the total)
----------------------------------------------------------------------
Group `moving_averages` (averages and trend, 13):

* SMA 10/20/50/100/200 (`rolling(n, min_periods=n)`) and EMA 10/20/50/100/200
  (`ewm(span=n, adjust=False, min_periods=n)`): +1 close above the average, −1 below, 0 equal.
* Ichimoku 9/26/52/26 (cloud drawn on the bar, computed with only the bars up to t − 26):
  +1 close above the cloud and tenkan > kijun; −1 close below the cloud and tenkan < kijun.
* Parabolic SAR (0.02/0.02/0.2): +1 long trend and close > SAR; −1 short trend and close < SAR.
* ATR trailing stop 14/3: +1 long trend and close > stop; −1 short trend and close < stop.

Group `oscillators` (8):

* RSI 14: +1 below 30 and rising; −1 above 70 and falling.
* Stochastic 14/3/3 (K = smoothed %K, D = mean of 3 K): +1 K and D below 20 and K > D;
  −1 K and D above 80 and K < D.
* CCI 20: +1 below −100 and rising; −1 above 100 and falling.
* ADX 14: +1 ADX > 20 and +DI > −DI; −1 ADX > 20 and +DI < −DI (ADX = exactly 20: 0).
* Williams %R 14: +1 below −80 and rising; −1 above −20 and falling.
* MACD 12/26/9: +1 histogram > 0, −1 < 0 (|histogram| ≤ 1e-9 × close: 0).
* MFI 14: +1 below 20 and rising; −1 above 80 and falling; NaN without the `volume` column
  or with volume all 0 in the last 14 bars.
* Bollinger 20/2: +1 close below the lower band; −1 above the upper.

«Rising» = x_t > x_{t−1} with the tolerance `TOL` (`_cmp`); «equal» comparisons within
`TOL × max(|a|, |b|)`. A vote that uses x_{t−1} is NaN if x_{t−1} is missing.

Label (integers, no rounding): with b votes at +1, v at −1 and n computable voters,
neutral if 10·|b − v| ≤ n (balance within ±0.1, exactly 0.1 included), strong if 2·|b − v| > n
(beyond ±0.5; exactly 0.5 is not strong), otherwise buy or sell. `score` =
round((b − v)/n, 6). With n < `MIN_VOTES` no label: «insufficient data». The
group labels follow the same thresholds on the group's votes only (without a minimum:
no computable voter = «insufficient data»).

No look-ahead: every vote at row t uses only the bars up to t (`rating_votes` is
causal, a test checks it by truncation) and the caller passes only the closed candles
(`last_closed`, the rule of `TradingEngine._closed_bars`). The pivots use the last
closed daily candle.

Only numpy, pandas, `strategy.indicators` and `utils.data_fetcher.interval_timedelta` at module
level: the file also runs in the browser (Pyodide, pandas 3).
"""

from __future__ import annotations

import math

import numpy as np
import pandas as pd

from strategy.indicators import (
    adx,
    atr_trailing_stop,
    bollinger,
    cci,
    ichimoku,
    macd_histogram,
    mfi,
    parabolic_sar,
    rsi,
    stochastic_k,
    williams_r,
)
from utils.data_fetcher import interval_timedelta

# ------------------------------------------------------------- Constants
TIMEFRAMES = ("15m", "1h", "1d")
# History downloaded for each timeframe: enough for SMA 200 and Ichimoku (78 bars) with margin.
TIMEFRAME_PERIODS = {"15m": "1mo", "1h": "3mo", "1d": "2y"}
MIN_VOTES = 8                  # minimum computable voters for a label
TOL = 1e-9                     # relative tolerance of the comparisons
TOTAL_VOTERS = 21

LABELS = {
    "strong_buy": "strong buy",
    "buy": "buy",
    "neutral": "neutral",
    "sell": "sell",
    "strong_sell": "strong sell",
}
INSUFFICIENT_TEXT = "insufficient data"
# `reason` of a timeframe with fewer than MIN_VOTES computable voters.
INSUFFICIENT_REASON = ("insufficient data: {n} computable indicators out of " + str(TOTAL_VOTERS)
                       + ", at least " + str(MIN_VOTES))
INSUFFICIENT_REASON_ONE = ("insufficient data: 1 computable indicator out of " + str(TOTAL_VOTERS)
                           + ", at least " + str(MIN_VOTES))
GROUPS = ("moving_averages", "oscillators")
COLUMNS_ERROR = "The technical consensus requires the columns 'high', 'low' and 'close'."

# Names of the voters (`name` key of `votes` and columns of `rating_votes`), in order, with the group.
VOTERS = (
    ("sma10", "moving_averages"), ("sma20", "moving_averages"), ("sma50", "moving_averages"),
    ("sma100", "moving_averages"), ("sma200", "moving_averages"),
    ("ema10", "moving_averages"), ("ema20", "moving_averages"), ("ema50", "moving_averages"),
    ("ema100", "moving_averages"), ("ema200", "moving_averages"),
    ("rsi14", "oscillators"), ("stoch14_3_3", "oscillators"), ("cci20", "oscillators"),
    ("adx14", "oscillators"), ("williams_r14", "oscillators"), ("macd12_26_9", "oscillators"),
    ("mfi14", "oscillators"), ("bollinger20_2", "oscillators"),
    ("psar", "moving_averages"), ("ichimoku9_26_52_26", "moving_averages"), ("atr_stop14_3", "moving_averages"),
)

# Text of `method` in the /api/rating response.
METHOD_TEXT = ("21 indicators on closed candles (10 moving averages, Ichimoku, Parabolic SAR, ATR trailing stop, "
                              "RSI, stochastic, CCI, ADX, Williams %R, MACD, MFI, Bollinger): vote +1 buy, 0 neutral, "
                              "−1 sell, non-computable excluded; balance = (buy − sell)/total; neutral within ±0.1, "
                              "strong beyond ±0.5; at least 8 computable indicators are required")


_GROUP_OF = dict(VOTERS)
# Margin after the end of the candle, like the bot (core/engine.py `_close_margin`): one minute, at
# at most a fifth of the duration.
_CLOSE_GRACE = pd.Timedelta(minutes=1)


# ------------------------------------------------------------------ Comparisons
def _cmp(a, b, scale=None):
    """
    Sign of a − b, vectorized: 0 if |a − b| ≤ TOL·max(|a|, |b|) (or TOL·|scale| if `scale` is given),
    NaN if a or b is missing.
    """
    a = np.asarray(a, dtype=float)
    b = np.asarray(b, dtype=float)
    ref = np.maximum(np.abs(a), np.abs(b)) if scale is None else np.abs(np.asarray(scale, dtype=float))
    diff = a - b
    with np.errstate(invalid="ignore"):
        out = np.where(np.abs(diff) <= TOL * ref, 0.0, np.sign(diff))
    return np.where(np.isnan(a) | np.isnan(b), np.nan, out)


def _vote(up, down, defined):
    """+1 where `up`, −1 where `down`, 0 elsewhere; NaN where `defined` is false."""
    up = np.asarray(up, dtype=bool)
    down = np.asarray(down, dtype=bool)
    out = np.where(up, 1.0, np.where(down, -1.0, 0.0))
    return np.where(np.asarray(defined, dtype=bool), out, np.nan)


def _zone_vote(x, low, high):
    """Oscillator: +1 below `low` and rising, −1 above `high` and falling (NaN without x_t or x_{t−1})."""
    x = np.asarray(x, dtype=float)
    prev = np.r_[np.nan, x[:-1]]
    move = _cmp(x, prev)
    with np.errstate(invalid="ignore"):
        up = (_cmp(x, low) < 0) & (move > 0)
        down = (_cmp(x, high) > 0) & (move < 0)
    return _vote(up, down, ~np.isnan(move))


# ------------------------------------------------------------------- Voters
def rating_votes(data: pd.DataFrame) -> pd.DataFrame:
    """
    Votes of the 21 indicators, one column per voter (names and order of `VOTERS`), same index as
    `data`: +1, 0, −1 or NaN (not computable). Causal: row t uses only the bars up to t.
    `high`, `low` and `close` are needed (`ValueError` otherwise); `volume` only for the MFI.
    """
    if not {"high", "low", "close"} <= set(data.columns):
        raise ValueError(COLUMNS_ERROR)
    h = data["high"].astype(float)
    lo = data["low"].astype(float)
    c = data["close"].astype(float)
    x = c.to_numpy(dtype=float)
    defined_c = ~np.isnan(x)
    out: dict[str, np.ndarray] = {}

    def above_below(level):
        s = _cmp(x, level)
        return _vote(s > 0, s < 0, ~np.isnan(s))

    for n in (10, 20, 50, 100, 200):
        out[f"sma{n}"] = above_below(c.rolling(n, min_periods=n).mean().to_numpy(dtype=float))
    for n in (10, 20, 50, 100, 200):
        out[f"ema{n}"] = above_below(c.ewm(span=n, adjust=False, min_periods=n).mean().to_numpy(dtype=float))

    out["rsi14"] = _zone_vote(rsi(c, 14).to_numpy(dtype=float), 30.0, 70.0)

    k = stochastic_k(h, lo, c, 14, 3)
    d = k.rolling(3, min_periods=3).mean()
    k_, d_ = k.to_numpy(dtype=float), d.to_numpy(dtype=float)
    kd = _cmp(k_, d_)
    with np.errstate(invalid="ignore"):
        up = (_cmp(k_, 20.0) < 0) & (_cmp(d_, 20.0) < 0) & (kd > 0)
        down = (_cmp(k_, 80.0) > 0) & (_cmp(d_, 80.0) > 0) & (kd < 0)
    out["stoch14_3_3"] = _vote(up, down, ~np.isnan(kd))

    out["cci20"] = _zone_vote(cci(h, lo, c, 20).to_numpy(dtype=float), -100.0, 100.0)

    dm = adx(h, lo, c, 14)
    strength = _cmp(dm["adx"].to_numpy(dtype=float), 20.0)
    direction = _cmp(dm["plus_di"].to_numpy(dtype=float), dm["minus_di"].to_numpy(dtype=float))
    with np.errstate(invalid="ignore"):
        out["adx14"] = _vote((strength > 0) & (direction > 0), (strength > 0) & (direction < 0),
                             ~(np.isnan(strength) | np.isnan(direction)))

    out["williams_r14"] = _zone_vote(williams_r(h, lo, c, 14).to_numpy(dtype=float), -80.0, -20.0)

    hist = _cmp(macd_histogram(c, 12, 26, 9).to_numpy(dtype=float), 0.0, scale=x)
    out["macd12_26_9"] = _vote(hist > 0, hist < 0, ~np.isnan(hist))

    if "volume" in data.columns:
        vol = data["volume"].astype(float)
        moving = (vol.abs() > 0).astype(float).where(vol.notna()).rolling(14, min_periods=14).max()
        flow = _zone_vote(mfi(h, lo, c, vol, 14).to_numpy(dtype=float), 20.0, 80.0)
        out["mfi14"] = np.where(moving.to_numpy(dtype=float) == 1.0, flow, np.nan)
    else:
        out["mfi14"] = np.full(len(x), np.nan)

    bands = bollinger(c, 20, 2.0)
    lower = _cmp(x, bands["lower"].to_numpy(dtype=float))
    upper = _cmp(x, bands["upper"].to_numpy(dtype=float))
    out["bollinger20_2"] = _vote(lower < 0, upper > 0, ~(np.isnan(lower) | np.isnan(upper)))

    ps = parabolic_sar(h, lo)
    trend = ps["trend"].to_numpy(dtype=float)
    side = _cmp(x, ps["sar"].to_numpy(dtype=float))
    with np.errstate(invalid="ignore"):
        out["psar"] = _vote((trend == 1) & (side > 0), (trend == -1) & (side < 0),
                            ~(np.isnan(trend) | np.isnan(side)))

    ich = ichimoku(h, lo, 9, 26, 52, 26)
    a, b = ich["senkou_a"].to_numpy(dtype=float), ich["senkou_b"].to_numpy(dtype=float)
    top = _cmp(x, np.maximum(a, b))
    bottom = _cmp(x, np.minimum(a, b))
    cross = _cmp(ich["tenkan"].to_numpy(dtype=float), ich["kijun"].to_numpy(dtype=float))
    with np.errstate(invalid="ignore"):
        out["ichimoku9_26_52_26"] = _vote((top > 0) & (cross > 0), (bottom < 0) & (cross < 0),
                                          ~(np.isnan(top) | np.isnan(bottom) | np.isnan(cross)))

    st = atr_trailing_stop(h, lo, c, 14, 3.0)
    trend = st["trend"].to_numpy(dtype=float)
    side = _cmp(x, st["stop"].to_numpy(dtype=float))
    with np.errstate(invalid="ignore"):
        out["atr_stop14_3"] = _vote((trend == 1) & (side > 0), (trend == -1) & (side < 0),
                                    ~(np.isnan(trend) | np.isnan(side)))

    frame = pd.DataFrame({name: out[name] for name, _ in VOTERS}, index=data.index)
    # A missing close votes nothing (the comparisons already give NaN; here for clarity).
    return frame.where(pd.Series(defined_c, index=data.index), np.nan, axis=0)


# ----------------------------------------------------------------- Labels
def _label(buy: int, sell: int, n: int) -> str | None:
    """Label from the integer counts: neutral if 10·|b − v| ≤ n, strong if 2·|b − v| > n."""
    if n <= 0:
        return None
    diff = buy - sell
    if 10 * abs(diff) <= n:
        return "neutral"
    strong = 2 * abs(diff) > n
    if diff > 0:
        return "strong_buy" if strong else "buy"
    return "strong_sell" if strong else "sell"


def _counts(votes: list) -> dict:
    buy = sum(1 for v in votes if v == 1)
    sell = sum(1 for v in votes if v == -1)
    neutral = sum(1 for v in votes if v == 0)
    n = buy + sell + neutral
    return {"buy": buy, "sell": sell, "neutral": neutral, "total": n, "missing": len(votes) - n}


def _group_summary(votes: list) -> dict:
    c = _counts(votes)
    label = _label(c["buy"], c["sell"], c["total"])
    return {"label": label, "label_text": LABELS[label] if label else INSUFFICIENT_TEXT,
            "score": round((c["buy"] - c["sell"]) / c["total"], 6) if c["total"] else None, **c}


def summarize(row) -> dict:
    """
    Summary of one row of `rating_votes`: label, text, balance, counts, groups and votes in
    order. With fewer than `MIN_VOTES` computable voters: `label` and `score` None, «insufficient
    data» and `reason`.
    """
    votes = []
    for name, _ in VOTERS:
        v = row[name]
        votes.append(None if v is None or (isinstance(v, float) and math.isnan(v)) or pd.isna(v) else int(v))
    c = _counts(votes)
    label = _label(c["buy"], c["sell"], c["total"]) if c["total"] >= MIN_VOTES else None
    out = {"label": label, "label_text": LABELS[label] if label else INSUFFICIENT_TEXT,
           "score": round((c["buy"] - c["sell"]) / c["total"], 6) if label else None, **c}
    if label is None:
        out["reason"] = INSUFFICIENT_REASON_ONE if c["total"] == 1 else INSUFFICIENT_REASON.format(n=c["total"])
    out["groups"] = {g: _group_summary([v for (name, grp), v in zip(VOTERS, votes) if grp == g]) for g in GROUPS}
    out["votes"] = [{"name": name, "group": grp, "vote": v} for (name, grp), v in zip(VOTERS, votes)]
    return out


def technical_rating(data: pd.DataFrame) -> dict:
    """
    Consensus on the last row of `data` (which must be closed candles): `summarize` plus `bar`
    (start of the candle, ISO) and `close`. No rows: `ValueError` «no closed candle».
    """
    if not len(data):
        raise ValueError("insufficient data: no closed candle")
    votes = rating_votes(data)
    out = {"bar": pd.Timestamp(data.index[-1]).isoformat(), "close": float(data["close"].iloc[-1])}
    out.update(summarize(votes.iloc[-1]))
    return out


# ------------------------------------------------- Filter in the backtest
# Labels allowed for a BUY in each mode: copy of `core.pipeline._RATING_ALLOWED` (a test compares them).
RATING_FILTER_ALLOWED = {"not_sell": ("strong_buy", "buy", "neutral"), "buy": ("strong_buy", "buy")}
RATING_SKIP_TEXT = "BUY skipped: 1d technical consensus of the closed day “{label_text}” with rating_filter={mode}"


def daily_rating_labels(daily: pd.DataFrame) -> pd.Series:
    """
    Consensus label of every day of `daily` (same rule as `summarize`: vote counts,
    `_label`, at least `MIN_VOTES` voters, otherwise None). Series of objects with the index of `daily`.
    """
    votes = rating_votes(daily)[[name for name, _ in VOTERS]]
    buy = (votes == 1).sum(axis=1)
    sell = (votes == -1).sum(axis=1)
    total = votes.notna().sum(axis=1)
    labels = [_label(int(b), int(v), int(n)) if n >= MIN_VOTES else None for b, v, n in zip(buy, sell, total)]
    return pd.Series(labels, index=daily.index, dtype=object)


def _naive_ns(index) -> pd.DatetimeIndex:
    index = pd.DatetimeIndex(index)
    if index.tz is not None:
        index = index.tz_convert("UTC").tz_localize(None)
    return index.as_unit("ns")


def labels_at(index: pd.Index, labels: pd.Series) -> pd.Series:
    """
    Label in force at every time of `index`: that of day D holds from the first bar with time
    ≥ D + 1 day (`merge_asof` backward: the close of `last_closed` without the minute of margin). None
    before the first day. Series of objects with `index`.
    """
    keys = _naive_ns(labels.index) + interval_timedelta("1d")
    left = pd.DataFrame({"t": _naive_ns(index), "pos": np.arange(len(index))}).sort_values("t", kind="stable")
    right = pd.DataFrame({"t": keys, "label": labels.to_numpy(dtype=object)}).sort_values("t", kind="stable")
    merged = pd.merge_asof(left, right, on="t", direction="backward").sort_values("pos")
    values = [None if pd.isna(v) else v for v in merged["label"]]
    return pd.Series(values, index=index, dtype=object)


def rating_allowed(index: pd.Index, daily: pd.DataFrame, mode: str) -> np.ndarray:
    """For every time of `index`, is the label in force allowed by the mode (missing = no)? Array of bool."""
    ok = RATING_FILTER_ALLOWED[mode]
    return np.array([x in ok for x in labels_at(index, daily_rating_labels(daily))], dtype=bool)


# ------------------------------------------------------------ Closed candles
def last_closed(data: pd.DataFrame, interval: str, now) -> pd.DataFrame:
    """
    Only the candles closed at `now` (UTC without time zone): the rule of `TradingEngine._closed_bars`
    without the download time. The last row stays only if start + duration + min(1 minute,
    duration/5) ≤ now; the others are closed because a newer one already exists.
    """
    if not len(data):
        return data
    duration = interval_timedelta(interval)
    end = pd.Timestamp(data.index[-1]) + duration + min(_CLOSE_GRACE, duration / 5)
    return data if end <= pd.Timestamp(now) else data.iloc[:-1]


# ---------------------------------------------------------------------- Pivot
def pivots(daily_closed: pd.DataFrame) -> dict | None:
    """
    Pivots from the last closed daily candle (H, L, C). Classic: P = (H + L + C)/3,
    R1 = 2P − L, S1 = 2P − H, R2 = P + (H − L), S2 = P − (H − L), R3 = H + 2(P − L),
    S3 = L − 2(H − P). Fibonacci: P ± 0.382 / 0.618 / 1.000 × (H − L). None without candles or with
    H, L or C missing.
    """
    if not len(daily_closed) or not {"high", "low", "close"} <= set(daily_closed.columns):
        return None
    last = daily_closed.iloc[-1]
    h, lo, c = float(last["high"]), float(last["low"]), float(last["close"])
    if not all(math.isfinite(v) for v in (h, lo, c)):
        return None
    p = (h + lo + c) / 3
    rng = h - lo
    classic = {"P": p, "R1": 2 * p - lo, "R2": p + rng, "R3": h + 2 * (p - lo),
               "S1": 2 * p - h, "S2": p - rng, "S3": lo - 2 * (h - p)}
    fib = {"P": p, "R1": p + 0.382 * rng, "R2": p + 0.618 * rng, "R3": p + rng,
           "S1": p - 0.382 * rng, "S2": p - 0.618 * rng, "S3": p - rng}
    return {"based_on": pd.Timestamp(daily_closed.index[-1]).date().isoformat(), "high": h, "low": lo,
            "close": c, "classic": classic, "fibonacci": fib}
