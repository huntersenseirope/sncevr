"""
strategy/indicators.py
======================
Technical indicators computed only with past data (no centered window).

Standard formulas, with the same default parameters as pandas_ta used in the
THESIS-fuzzylogic-stocks thesis (alessandroiva): Wilder's RSI 14, MACD 12/26/9,
stochastic %K 14 smoothed over 3. Code written from scratch (the thesis repo
has no license).

Wilder's ATR and ADX, Bollinger bands, Donchian channel,
Williams %R, CCI, OBV and MFI, written from the public definitions (J. Welles
Wilder, «New Concepts in Technical Trading Systems», 1978; John Bollinger;
Richard Donchian; Larry Williams; Donald Lambert, 1980; Joseph Granville, 1963;
Gene Quong and Avrum Soudack), with no code taken from libraries. The value at
bar t uses only the bars up to t: computed on `data[:t+1]` it equals the one
on the whole series (`tests/test_indicators.py`). Before the bar where the
window is full the value is NaN; OBV has no warm-up. On flat prices
(zero range) the ratios give the neutral value instead of NaN: Williams
%R −50, CCI 0, MFI 50, +DI/−DI 0, DX 0, Bollinger bands closed on the price.
Bollinger and CCI are computed window by window with NumPy, not with
`rolling().std()`, which with pandas 2 and 3 gives different numbers after level jumps
and on flat prices.

Parabolic SAR (Wilder, 1978), Ichimoku Kinko
Hyo (Goichi Hosoda) and ATR trailing stop in the public stop-and-reverse form on the
close (thinkorswim, StockCharts). Code written from scratch from the public
definitions, no strategy uses them yet. SAR and stop are NumPy loops with the
state in Python floats; Ichimoku does not return the chikou span (it would use
future bars) and aligns the cloud to the bar where the chart draws it, computed with
only the bars up to t − displacement.

Only NumPy and pandas at module level: the file also runs in the browser
(Pyodide, pandas 3).
"""

from __future__ import annotations

import numpy as np
import pandas as pd


def rsi(close: pd.Series, window: int = 14) -> pd.Series:
    """Wilder's RSI: exponential averages with α = 1/window of gains and losses."""
    delta = close.diff()
    gain = delta.clip(lower=0).ewm(alpha=1 / window, adjust=False, min_periods=window).mean()
    loss = (-delta).clip(lower=0).ewm(alpha=1 / window, adjust=False, min_periods=window).mean()
    with np.errstate(divide="ignore", invalid="ignore"):
        out = 100 - 100 / (1 + gain / loss)
    out[(gain == 0) & (loss == 0)] = 50.0          # flat price: neutral
    return out.where(gain.notna())


def macd_histogram(close: pd.Series, fast: int = 12, slow: int = 26, signal: int = 9) -> pd.Series:
    """MACD histogram: (fast EMA − slow EMA) − its signal EMA. NaN for the first slow−1 bars."""
    ema = lambda s, n: s.ewm(span=n, adjust=False).mean()  # noqa: E731
    line = ema(close, fast) - ema(close, slow)
    hist = line - ema(line, signal)
    hist.iloc[: slow - 1] = np.nan
    return hist


def stochastic_k(high: pd.Series, low: pd.Series, close: pd.Series, window: int = 14, smooth: int = 3) -> pd.Series:
    """Smoothed %K: average over `smooth` bars of 100 × (close − minimum) / (maximum − minimum)."""
    lowest = low.rolling(window, min_periods=window).min()
    highest = high.rolling(window, min_periods=window).max()
    span = highest - lowest
    raw = 100 * (close - lowest) / span.where(span > 0)
    raw = raw.where(span != 0, 50.0).where(span.notna())
    return raw.rolling(smooth, min_periods=smooth).mean()


# ================================================================ Volatility, trend and volume
def _check_window(name: str, value, minimum: int = 1) -> int:
    """Integer window >= `minimum` (no booleans or decimals), otherwise `ValueError`."""
    if isinstance(value, bool) or not isinstance(value, (int, np.integer)) or int(value) < minimum:
        raise ValueError(f"{name} must be an integer >= {minimum}, received {value!r}.")
    return int(value)


def _check_positive(name: str, value) -> float:
    """Finite number > 0 (no booleans or text), otherwise `ValueError`."""
    if isinstance(value, bool) or not isinstance(value, (int, float, np.integer, np.floating)):
        raise ValueError(f"{name} must be a number > 0, received {value!r}.")
    if not np.isfinite(value) or value <= 0:
        raise ValueError(f"{name} must be a finite number > 0, received {value!r}.")
    return float(value)


def _float(s: pd.Series) -> pd.Series:
    return s.astype(float)


def _rolling_windows(x: np.ndarray, window: int):
    """
    Windows of `window` bars ending at bars window−1, …, n−1 (`sliding_window_view`),
    their mean and whether they are flat (maximum = minimum). Each window is computed on its own, without the
    «online» sums of `rolling()`: no error dragging along after a level jump, and the same numbers
    with pandas 2 (server) and 3 (browser). None if there are fewer than `window` bars.
    """
    if len(x) < window:
        return None
    win = np.lib.stride_tricks.sliding_window_view(x, window)
    return win, win.mean(axis=1), win.max(axis=1) == win.min(axis=1)


def wilder_average(values: pd.Series, window: int) -> pd.Series:
    """
    Wilder average (RMA): the first value is the simple mean of the first `window`
    non-NaN values, at the bar of the last of them; then
    M_t = (M_{t−1}·(window − 1) + x_t) / window. Initial NaNs are skipped; a NaN
    after the seed gives NaN on that bar and the average restarts from the previous value.
    """
    window = _check_window("window", window)
    x = values.to_numpy(dtype=float)
    out = np.full(len(x), np.nan)
    seen = 0
    total = 0.0
    prev = np.nan
    for i, v in enumerate(x):
        if np.isnan(v):
            continue
        if seen < window:
            total += v
            seen += 1
            if seen == window:
                prev = total / window
                out[i] = prev
        else:
            prev = (prev * (window - 1) + v) / window
            out[i] = prev
    return pd.Series(out, index=values.index)


def true_range(high: pd.Series, low: pd.Series, close: pd.Series) -> pd.Series:
    """
    Wilder's true range: max(H − L, |H − C_{t−1}|, |L − C_{t−1}|). On the first bar,
    with no previous close, it is H − L.
    """
    h, lo, c = _float(high), _float(low), _float(close)
    prev = c.shift(1)
    tr = pd.concat([h - lo, (h - prev).abs(), (lo - prev).abs()], axis=1).max(axis=1, skipna=False)
    if len(tr):
        tr.iloc[0] = h.iloc[0] - lo.iloc[0]
    return tr


def atr(high: pd.Series, low: pd.Series, close: pd.Series, window: int = 14) -> pd.Series:
    """
    Wilder's Average True Range: Wilder average of the true range. First defined bar:
    `window − 1` (the true range of bar 0 is H − L; inside `adx` instead bar 0 has no
    TR, because +DM and −DM start from bar 1).
    """
    window = _check_window("window", window)
    return wilder_average(true_range(high, low, close), window)


def mean_sigma(close: pd.Series, window: int) -> tuple[pd.Series, pd.Series]:
    """
    Simple mean and population standard deviation (ddof = 0) of `window` closes, computed window by
    window (`_rolling_windows`). Flat window (maximum = minimum): mean = that price and σ = 0, even for
    prices not exact in binary like 1.1. A window with a NaN gives NaN. First defined bar: `window − 1`.
    """
    window = _check_window("window", window, 2)
    c = _float(close)
    x = c.to_numpy(dtype=float)
    middle = np.full(len(x), np.nan)
    sigma = np.full(len(x), np.nan)
    rolled = _rolling_windows(x, window)
    if rolled is not None:
        win, mean, flat = rolled
        sd = np.sqrt(((win - mean[:, None]) ** 2).mean(axis=1))
        middle[window - 1:] = np.where(flat, win[:, -1], mean)
        sigma[window - 1:] = np.where(flat, 0.0, sd)
    return pd.Series(middle, index=c.index), pd.Series(sigma, index=c.index)


def bollinger(close: pd.Series, window: int = 20, k: float = 2.0) -> pd.DataFrame:
    """
    Bollinger bands: `middle` = simple mean of `window` closes, `upper`/`lower` =
    middle ± k·σ, with mean and σ of `mean_sigma` (population σ, ddof = 0; NaN and flat
    windows as described there). First defined bar: `window − 1`.
    """
    window = _check_window("window", window, 2)
    k = _check_positive("k", k)
    middle, sigma = mean_sigma(close, window)
    return pd.DataFrame({"middle": middle, "upper": middle + k * sigma, "lower": middle - k * sigma},
                        index=middle.index)


def donchian(high: pd.Series, low: pd.Series, window: int = 20) -> pd.DataFrame:
    """
    Donchian channel over the last `window` bars, **current bar included**:
    `upper` = highest high, `lower` = lowest low, `middle` = their mean.
    For a breakout («close above the high of the previous bars») compare with
    `upper.shift(1)`. First defined bar: `window − 1`.
    """
    window = _check_window("window", window)
    upper = _float(high).rolling(window, min_periods=window).max()
    lower = _float(low).rolling(window, min_periods=window).min()
    return pd.DataFrame({"upper": upper, "lower": lower, "middle": (upper + lower) / 2})


def williams_r(high: pd.Series, low: pd.Series, close: pd.Series, window: int = 14) -> pd.Series:
    """
    Williams %R = −100·(maximum − close)/(maximum − minimum) over the last `window` bars,
    between −100 and 0; −50 if maximum = minimum. First defined bar: `window − 1`.
    """
    window = _check_window("window", window)
    channel = donchian(high, low, window)
    span = channel["upper"] - channel["lower"]
    raw = -100 * (channel["upper"] - _float(close)) / span.where(span > 0)
    return raw.where(span != 0, -50.0).where(span.notna())


def cci(high: pd.Series, low: pd.Series, close: pd.Series, window: int = 20, constant: float = 0.015) -> pd.Series:
    """
    Lambert's Commodity Channel Index: typical price TP = (H + L + C)/3,
    CCI = (TP − mean(TP)) / (constant · mean absolute deviation of TP from its mean),
    all over the last `window` bars. 0 if the window is flat (maximum = minimum of the typical
    price: with prices like 1.1 the mean does not come out exact and the ratio of two residuals would give
    ±66.67) or if the mean deviation is zero. First defined bar: `window − 1`.
    """
    window = _check_window("window", window, 2)
    constant = _check_positive("constant", constant)
    tp = (_float(high) + _float(low) + _float(close)) / 3
    x = tp.to_numpy(dtype=float)
    mean = np.full(len(x), np.nan)
    dev = np.full(len(x), np.nan)
    flat = np.zeros(len(x), dtype=bool)
    rolled = _rolling_windows(x, window)
    if rolled is not None:
        win, m, still = rolled
        mean[window - 1:] = m
        dev[window - 1:] = np.abs(win - m[:, None]).mean(axis=1)
        flat[window - 1:] = still
    with np.errstate(divide="ignore", invalid="ignore"):
        out = (x - mean) / (constant * dev)
    out = np.where(flat | (dev == 0), 0.0, out)
    return pd.Series(out, index=tp.index)


def obv(close: pd.Series, volume: pd.Series) -> pd.Series:
    """
    Granville's On-Balance Volume: 0 on the first bar, then the volume is added if the
    close rises, subtracted if it falls, nothing if it is equal. No warm-up; the
    level depends on where the series starts, the changes do not.

    NaN: a bar with a NaN close or volume is NaN and does not contribute; neither does
    the bar after a NaN close (the comparison is missing). The level resumes from there,
    with the missing bars skipped.
    """
    c, v = _float(close), _float(volume)
    direction = np.sign(c.diff()).fillna(0.0)
    level = (direction * v.fillna(0.0)).cumsum()
    return level.where(c.notna() & v.notna())


def adx(high: pd.Series, low: pd.Series, close: pd.Series, window: int = 14) -> pd.DataFrame:
    """
    Wilder's Directional Movement. From bar 1:
    +DM = H_t − H_{t−1} if it is > 0 and > L_{t−1} − L_t, otherwise 0;
    −DM = L_{t−1} − L_t if it is > 0 and > H_t − H_{t−1}, otherwise 0;
    TR = true range with the previous close (here missing on bar 0, while `atr()` uses
    TR₀ = H − L: that is why the ATR starts from bar n−1 and the DIs from n). TR, +DM and −DM have
    the same NaN mask: a bar where one of them is missing is skipped in all three, so
    the three averages stay aligned. Wilder averages of TR, +DM and −DM
    (`wilder_average`, the ratio is that of Wilder's sums): +DI = 100·+DM/TR,
    −DI = 100·−DM/TR, defined from bar `window`; DX = 100·|+DI − −DI|/(+DI + −DI);
    `adx` = Wilder average of DX, defined from bar `2·window − 1`. With zero mean TR
    +DI and −DI are 0, with +DI + −DI = 0 DX is 0.
    """
    window = _check_window("window", window, 2)
    h, lo = _float(high), _float(low)
    up = h.diff()
    down = -lo.diff()
    tr = true_range(high, low, close)
    if len(tr):
        tr.iloc[0] = np.nan                      # the directional movement starts from bar 1
    ok = up.notna() & down.notna() & tr.notna()
    plus_dm = up.where((up > down) & (up > 0), 0.0).where(ok)
    minus_dm = down.where((down > up) & (down > 0), 0.0).where(ok)
    tr = tr.where(ok)
    tr_avg = wilder_average(tr, window)
    with np.errstate(divide="ignore", invalid="ignore"):
        plus_di = (100 * wilder_average(plus_dm, window) / tr_avg).where(tr_avg != 0, 0.0).where(tr_avg.notna())
        minus_di = (100 * wilder_average(minus_dm, window) / tr_avg).where(tr_avg != 0, 0.0).where(tr_avg.notna())
        total = plus_di + minus_di
        dx = (100 * (plus_di - minus_di).abs() / total).where(total != 0, 0.0).where(total.notna())
    return pd.DataFrame({"plus_di": plus_di, "minus_di": minus_di, "adx": wilder_average(dx, window)})


def mfi(high: pd.Series, low: pd.Series, close: pd.Series, volume: pd.Series, window: int = 14) -> pd.Series:
    """
    Money Flow Index: typical price TP = (H + L + C)/3, flow = TP·volume, positive if
    TP rises relative to the previous bar, negative if it falls, none if equal (and on
    bar 0). MFI = 100·positive/(positive + negative) over the last `window` bars,
    i.e. 100 − 100/(1 + ratio); 50 if there is no flow. First defined bar: `window`.
    """
    window = _check_window("window", window)
    tp = (_float(high) + _float(low) + _float(close)) / 3
    flow = tp * _float(volume)
    change = tp.diff()
    pos = flow.where(change > 0, 0.0).where(change.notna())
    neg = flow.where(change < 0, 0.0).where(change.notna())
    pos_sum = pos.rolling(window, min_periods=window).sum()
    neg_sum = neg.rolling(window, min_periods=window).sum()
    total = pos_sum + neg_sum
    with np.errstate(divide="ignore", invalid="ignore"):
        out = 100 * pos_sum / total
    return out.where(total != 0, 50.0).where(total.notna())


# ================================================================ Parabolic SAR, Ichimoku and ATR stop
def parabolic_sar(high: pd.Series, low: pd.Series, af_start: float = 0.02, af_step: float = 0.02,
                  af_max: float = 0.2) -> pd.DataFrame:
    """
    Wilder's Parabolic SAR (1978). Columns `sar` and `trend` (+1.0 long, −1.0 short, NaN).

    Start on the first two valid bars b0, b1: long if H1 − H0 ≥ L0 − L1 (SAR = min(L0, L1),
    EP = max(H0, H1)), otherwise short (SAR = max(H0, H1), EP = min(L0, L1)); AF = `af_start`.
    b0 stays NaN, the first defined bar is b1. Then, when long:
    cand = SAR + AF·(EP − SAR), limited to min(cand, L of the two previous valid bars); if
    L_t < cand (strict break) it reverses: SAR = max(EP, H_t, H_{t−1}), EP = L_t, AF = af_start;
    otherwise SAR = cand and, at every new high above EP, EP = H_t and AF = min(AF + af_step, af_max).
    When short it is symmetric (max with the highs, H_t > cand, SAR = min(EP, L_t, L_{t−1})).

    Use without look-ahead: the `trend` of row t is known at the close of t and decides the position
    on bar t + 1. On the reversal bar `sar` is already the new SAR, computed with H_t/L_t.

    The strict break and the start may differ from other libraries (TA-Lib, for example,
    already reverses on the touch): the values converge after the first reversal.

    A bar with a NaN H or L is NaN and the state stays as it is: same as computing on `dropna()`
    and then `reindex`. On flat prices SAR = the exact price and trend +1, with no alternations.
    """
    af_start = _check_positive("af_start", af_start)
    af_step = _check_positive("af_step", af_step)
    af_max = _check_positive("af_max", af_max)
    if af_start > af_max:
        raise ValueError(f"af_start ({af_start!r}) cannot exceed af_max ({af_max!r}).")
    h_all = high.to_numpy(dtype=float)
    l_all = low.to_numpy(dtype=float)
    sar = np.full(len(h_all), np.nan)
    trend = np.full(len(h_all), np.nan)
    keep = np.flatnonzero(~(np.isnan(h_all) | np.isnan(l_all)))
    if len(keep) >= 2:
        h = [float(v) for v in h_all[keep]]
        lo = [float(v) for v in l_all[keep]]
        up = h[1] - h[0] >= lo[0] - lo[1]
        if up:
            s, ep = min(lo[0], lo[1]), max(h[0], h[1])
        else:
            s, ep = max(h[0], h[1]), min(lo[0], lo[1])
        af = af_start
        sar[keep[1]] = s
        trend[keep[1]] = 1.0 if up else -1.0
        for j in range(2, len(h)):
            if up:
                cand = min(s + af * (ep - s), lo[j - 1], lo[j - 2])
                if lo[j] < cand:
                    s, up, ep, af = max(ep, h[j], h[j - 1]), False, lo[j], af_start
                else:
                    s = cand
                    if h[j] > ep:
                        ep, af = h[j], min(af + af_step, af_max)
            else:
                cand = max(s + af * (ep - s), h[j - 1], h[j - 2])
                if h[j] > cand:
                    s, up, ep, af = min(ep, lo[j], lo[j - 1]), True, h[j], af_start
                else:
                    s = cand
                    if lo[j] < ep:
                        ep, af = lo[j], min(af + af_step, af_max)
            sar[keep[j]] = s
            trend[keep[j]] = 1.0 if up else -1.0
    return pd.DataFrame({"sar": sar, "trend": trend}, index=high.index)


def ichimoku(high: pd.Series, low: pd.Series, tenkan: int = 9, kijun: int = 26, senkou: int = 52,
             displacement: int = 26) -> pd.DataFrame:
    """
    Goichi Hosoda's Ichimoku Kinko Hyo, without look-ahead. Columns:
    `tenkan` and `kijun` = half of the Donchian channel over `tenkan` and `kijun` bars (current bar
    included); `senkou_a` = (tenkan + kijun)/2 and `senkou_b` = half of the channel over `senkou` bars,
    **shifted forward** by `displacement`: row t holds the cloud the chart draws
    on bar t, computed with only the bars up to t − displacement. No value projected
    beyond the last bar; for the «leading» values (those the chart draws in the future) call
    with `displacement=0`. TradingView shifts the cloud by displacement − 1 bars: to
    compare with its values use `displacement=25`.

    The chikou span (close shifted back) is NOT returned: at bar t it would use the close of
    t + displacement. The equivalent comparison without the future is close against
    `close.shift(displacement)`.

    First defined bar with the 9/26/52/26 defaults: tenkan 8, kijun 25, senkou_a 51, senkou_b 77.
    A NaN in H or L gives NaN as long as the window contains it. Flat prices: exact level everywhere.
    """
    tenkan = _check_window("tenkan", tenkan)
    kijun = _check_window("kijun", kijun)
    senkou = _check_window("senkou", senkou)
    displacement = _check_window("displacement", displacement, 0)
    conv = donchian(high, low, tenkan)["middle"]
    base = donchian(high, low, kijun)["middle"]
    span_b = donchian(high, low, senkou)["middle"]
    return pd.DataFrame({
        "tenkan": conv.to_numpy(dtype=float),
        "kijun": base.to_numpy(dtype=float),
        "senkou_a": ((conv + base) / 2).shift(displacement).to_numpy(dtype=float),
        "senkou_b": span_b.shift(displacement).to_numpy(dtype=float),
    }, index=high.index)


def atr_trailing_stop(high: pd.Series, low: pd.Series, close: pd.Series, window: int = 14,
                      k: float = 3.0) -> pd.DataFrame:
    """
    ATR trailing stop in the public stop-and-reverse form on the close (thinkorswim ATRTrailingStop,
    StockCharts «ATR Trailing Stops»). Columns `stop` and `trend` (+1.0 long, −1.0 short, NaN).
    It matches thinkorswim's «unmodified» form with Wilder's ATR, stop from the current close and
    strict break. 14 bars and 3 ATRs are a project choice, not verified on Plus500.
    Other platforms use other defaults and variants (for example StockCharts: 21-period ATR,
    multiplier 3 and long stop from the highest close instead of the current close), so the numbers
    may differ.

    A = `atr(high, low, close, window)`. Start on the first bar with valid close and A: long,
    stop = C − k·A. When long: if C_t < stop_{t−1} (strict break) it goes short with
    stop = C_t + k·A_t, otherwise stop = max(stop_{t−1}, C_t − k·A_t). When short: if
    C_t > stop_{t−1} it goes long with stop = C_t − k·A_t, otherwise stop = min(stop_{t−1}, C_t + k·A_t).
    Long-only use: bars with trend +1; row t is compared with the close of t + 1.

    A bar with a NaN close or A is NaN and the state stays as it is (a NaN close at bar j gives NaN
    also at j + 1, where the previous close is missing for the true range). Flat prices: A = 0,
    stop = price, trend +1.
    """
    window = _check_window("window", window)
    k = _check_positive("k", k)
    c = close.to_numpy(dtype=float)
    a = atr(high, low, close, window).to_numpy(dtype=float)
    stop = np.full(len(c), np.nan)
    trend = np.full(len(c), np.nan)
    level = None
    up = True
    for i in range(len(c)):
        ci, ai = float(c[i]), float(a[i])
        if np.isnan(ci) or np.isnan(ai):
            continue
        if level is None:
            level, up = ci - k * ai, True
        elif up:
            if ci < level:
                level, up = ci + k * ai, False
            else:
                level = max(level, ci - k * ai)
        else:
            if ci > level:
                level, up = ci - k * ai, True
            else:
                level = min(level, ci + k * ai)
        stop[i] = level
        trend[i] = 1.0 if up else -1.0
    return pd.DataFrame({"stop": stop, "trend": trend}, index=high.index)
